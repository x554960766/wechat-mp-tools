/**
 * 公众号管理页面组件
 */
const AccountsPage = {
    accounts: [],

    render() {
        return `
            <div class="page-header">
                <h2 class="page-title">公众号管理</h2>
                <p class="page-description">搜索、收藏和管理您关注的微信公众号</p>
            </div>

            <!-- 搜索与添加区域 -->
            <div class="card" style="margin-bottom: var(--spacing-lg);">
                <div class="card-header">
                    <h3 class="card-title">🔍 搜索并添加公众号</h3>
                </div>
                <div style="display: flex; gap: var(--spacing-sm);">
                    <div class="search-box" style="flex: 1; max-width: none;">
                        <svg class="search-icon" viewBox="0 0 24 24" fill="none">
                            <circle cx="11" cy="11" r="8" stroke="currentColor" stroke-width="2"/>
                            <line x1="21" y1="21" x2="16.65" y2="16.65" stroke="currentColor" stroke-width="2" stroke-linecap="round"/>
                        </svg>
                        <input type="text" class="form-input" id="search-account-input"
                                placeholder="输入公众号名称（如 人民日报、新华社）或粘贴任意微信文章链接..."
                                onkeydown="if(event.key==='Enter') AccountsPage.search()">
                    </div>
                    <button class="btn btn-primary" onclick="AccountsPage.search()" id="btn-search-account">
                        搜索 / 解析
                    </button>
                </div>
                <div id="search-results" class="search-results"></div>
            </div>

            <!-- 已收藏列表 -->
            <div class="card">
                <div class="card-header">
                    <h3 class="card-title">⭐ 已收藏的公众号</h3>
                    <span class="badge badge-info" id="accounts-count">0 个</span>
                </div>
                <div id="accounts-list" class="animate-stagger">
                    <div class="loading-screen" style="min-height: 200px;">
                        <div class="spinner"></div>
                        <p>加载中...</p>
                    </div>
                </div>
            </div>
        `;
    },

    async init() {
        await this.loadAccounts();
    },

    async loadAccounts() {
        try {
            const data = await API.accounts.list();
            this.accounts = data.accounts || [];
            this.renderAccounts();
        } catch (err) {
            document.getElementById('accounts-list').innerHTML =
                '<div class="empty-state"><p class="empty-state-desc">加载失败，请检查网络连接</p></div>';
        }
    },

    renderAccounts() {
        const container = document.getElementById('accounts-list');
        const countBadge = document.getElementById('accounts-count');
        if (!container) return;

        if (countBadge) countBadge.textContent = `${this.accounts.length} 个`;

        if (this.accounts.length === 0) {
            container.innerHTML = `
                <div class="empty-state">
                    <div class="empty-state-icon">
                        <svg viewBox="0 0 24 24" fill="none" width="80" height="80">
                            <path d="M17 21V19C17 16.79 15.21 15 13 15H5C2.79 15 1 16.79 1 19V21" stroke="currentColor" stroke-width="1.5"/>
                            <circle cx="9" cy="7" r="4" stroke="currentColor" stroke-width="1.5"/>
                            <path d="M23 21V19C23 17.34 21.94 15.91 20.44 15.34" stroke="currentColor" stroke-width="1.5"/>
                            <path d="M16.44 3.34C17.94 3.91 19 5.34 19 7C19 8.66 17.94 10.09 16.44 10.66" stroke="currentColor" stroke-width="1.5"/>
                        </svg>
                    </div>
                    <h3 class="empty-state-title">还没有收藏的公众号</h3>
                    <p class="empty-state-desc" style="max-width: 480px; margin: 0 auto;">
                        在上方搜索框输入公众号名称或粘贴微信文章链接，点击「搜索 / 解析」即可收藏。
                    </p>
                </div>
            `;
            return;
        }

        container.innerHTML = this.accounts.map(acc => {
            const safeName = acc.nickname.replace(/'/g, "\\'");
            return `
            <div class="account-card" data-fakeid="${acc.fakeid}" style="cursor: pointer;" onclick="AccountsPage.openArticles('${acc.fakeid}', '${safeName}')">
                ${acc.round_head_img
                    ? `<img class="account-avatar" src="${acc.round_head_img}" alt="${acc.nickname}" onerror="this.style.display='none'; this.nextElementSibling.style.display='flex';">
                       <div class="account-avatar-placeholder" style="display: none;">${acc.nickname.charAt(0)}</div>`
                    : `<div class="account-avatar-placeholder">${acc.nickname.charAt(0)}</div>`
                }
                <div class="account-info">
                    <div class="account-name">${acc.nickname}</div>
                    <div class="account-id">${acc.alias ? '@' + acc.alias : ''} · ${acc.fakeid.substring(0, 10)}...</div>
                    ${acc.signature ? `<div style="font-size: 0.78rem; color: var(--text-muted); margin-top: 2px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;">${acc.signature}</div>` : ''}
                </div>
                <div class="account-actions">
                    <button class="btn btn-sm btn-primary" onclick="event.stopPropagation(); AccountsPage.openArticles('${acc.fakeid}', '${safeName}')">
                        📰 文章
                    </button>
                    <button class="btn btn-sm" style="background: rgba(255, 152, 0, 0.12); color: #ff9800; border: 1px solid rgba(255, 152, 0, 0.25);" onclick="event.stopPropagation(); AccountsPage.showRssModal('${acc.fakeid}', '${safeName}')">
                        📡 RSS
                    </button>
                    <button class="btn btn-sm btn-danger" onclick="event.stopPropagation(); AccountsPage.removeAccount('${acc.fakeid}', '${safeName}')">
                        🗑
                    </button>
                </div>
            </div>
        `}).join('');
    },

    async search() {
        const input = document.getElementById('search-account-input');
        const keyword = input?.value.trim();
        if (!keyword) {
            Toast.warning('请输入搜索关键字');
            return;
        }

        const btn = document.getElementById('btn-search-account');
        const results = document.getElementById('search-results');

        btn.disabled = true;
        btn.textContent = '搜索中...';
        results.innerHTML = '<div style="padding: 16px; text-align: center;"><div class="spinner" style="margin: 0 auto;"></div></div>';

        try {
            const data = await API.accounts.search(keyword);
            const items = data.results || [];

            if (items.length === 0) {
                results.innerHTML = `
                    <div style="padding: 16px; text-align: center; color: var(--text-muted);">
                        未找到匹配的公众号
                    </div>
                `;
                return;
            }

            // 检查哪些已收藏
            const savedIds = new Set(this.accounts.map(a => a.fakeid));

            results.innerHTML = items.map(item => `
                <div class="account-card">
                    ${item.round_head_img
                        ? `<img class="account-avatar" src="${item.round_head_img}" alt="${item.nickname}" onerror="this.outerHTML='<div class=\\'account-avatar-placeholder\\'>${item.nickname.charAt(0)}</div>'">`
                        : `<div class="account-avatar-placeholder">${item.nickname.charAt(0)}</div>`
                    }
                    <div class="account-info">
                        <div class="account-name">${item.nickname}</div>
                        <div class="account-id">${item.alias ? '@' + item.alias : ''} · ${item.fakeid.substring(0, 10)}...</div>
                        ${item.signature ? `<div style="font-size: 0.78rem; color: var(--text-muted); margin-top: 2px;">${item.signature}</div>` : ''}
                    </div>
                    <div class="account-actions">
                        ${savedIds.has(item.fakeid)
                            ? '<span class="badge badge-success">已收藏</span>'
                            : `<button class="btn btn-sm btn-success" onclick="AccountsPage.addAccount(${JSON.stringify(item).replace(/"/g, '&quot;')})">
                                + 收藏
                               </button>`
                        }
                    </div>
                </div>
            `).join('');

        } catch (err) {
            results.innerHTML = `
                <div style="padding: 16px; text-align: center; color: var(--error);">
                    搜索失败: ${err.message}
                </div>
            `;
        } finally {
            btn.disabled = false;
            btn.textContent = '搜索';
        }
    },

    async addAccount(accountData) {
        try {
            await API.accounts.add(accountData);
            Toast.success(`已收藏: ${accountData.nickname}`);
            await this.loadAccounts();
            // 刷新搜索结果
            const input = document.getElementById('search-account-input');
            if (input?.value.trim()) {
                await this.search();
            }
        } catch (err) {
            // error already shown by API
        }
    },

    openArticles(fakeid, name) {
        Router.navigate('articles', { fakeid: fakeid, name: name });
    },

    async removeAccount(fakeid, nickname) {
        Modal.confirm('删除确认', `确定要从收藏中移除「${nickname}」吗？`, async () => {
            try {
                await API.accounts.remove(fakeid);
                Toast.success(`已移除: ${nickname}`);
                await AccountsPage.loadAccounts();
            } catch (err) {
                // error shown by API
            }
        });
    },

    async showRssModal(fakeid, nickname) {
        if (this._openingRssModal) return;
        this._openingRssModal = true;

        // Fetch current subscription status and global upload setting BEFORE mounting overlay
        let sub = null;
        let globalUploadEnabled = false;
        let settings = {};
        try {
            const [subsRes, settingsRes] = await Promise.all([
                API.accounts.rssSubscriptions(),
                API.settings.get(),
            ]);
            sub = (subsRes.subscriptions || []).find(s => s.fakeid === fakeid);
            settings = settingsRes || {};
            globalUploadEnabled = !!settings.rss_upload_enabled;
        } catch (err) {
            console.error("加载订阅状态失败", err);
        } finally {
            this._openingRssModal = false;
        }

        // Remove existing modal if any
        const existing = document.getElementById('rss-modal-overlay');
        if (existing) existing.remove();

        const overlay = document.createElement('div');
        overlay.id = 'rss-modal-overlay';
        overlay.className = 'modal-overlay active';
        document.body.appendChild(overlay);

        let baseOrigin = (settings.rss_base_url || '').trim().replace(/\/+$/, '');
        if (baseOrigin && !/^https?:\/\//i.test(baseOrigin)) {
            baseOrigin = 'https://' + baseOrigin;
        }
        baseOrigin = baseOrigin || window.location.origin;
        const token = (settings.rss_token || '').trim();
        const tokenQuery = token ? `?token=${encodeURIComponent(token)}` : '';
        const rssUrl = `${baseOrigin}/api/articles/rss/${encodeURIComponent(nickname)}${tokenQuery}`;

        let isSubscribed = sub ? !!sub.enabled : false;
        let interval = sub ? (parseInt(sub.interval_minutes, 10) || 60) : 60;
        let scheduleEnabled = !!(sub && sub.schedule_enabled);
        let intervalSchedules = Array.isArray(sub?.interval_schedules)
            ? sub.interval_schedules.map(r => ({
                start: r.start || '08:00',
                end: r.end === '24:00' ? '00:00' : (r.end || '22:00'),
                interval_minutes: parseInt(r.interval_minutes, 10) || 60,
            }))
            : [];
        let globalScheduleEnabled = !!(
            settings.rss_interval_schedules_enabled
            && Array.isArray(settings.rss_interval_schedules)
            && settings.rss_interval_schedules.length > 0
        );

        const defaultSchedulePreset = () => ([
            { start: '08:00', end: '22:00', interval_minutes: 15 },
            { start: '22:00', end: '08:00', interval_minutes: 120 },
        ]);

        const escapeHtml = (str) => String(str ?? '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;');

        const buildIntervalOptions = (selectedVal, isRule = false) => {
            const baseOptions = [5, 10, 15, 30, 60, 120, 180, 240, 360, 720, 1440];
            const val = parseInt(selectedVal, 10) || 60;
            const list = baseOptions.includes(val) ? baseOptions : [...baseOptions, val].sort((a, b) => a - b);
            return list.map(m => {
                const label = this.formatRssIntervalOption(m, isRule);
                return `<option value="${m}" ${m === val ? 'selected' : ''}>${label}</option>`;
            }).join('');
        };

        const syncScheduleRowsFromDom = () => {
            const rows = overlay.querySelectorAll('.rss-schedule-row');
            if (!rows.length) return;
            intervalSchedules = Array.from(rows).map(row => ({
                start: row.querySelector('.rss-rule-start')?.value || '08:00',
                end: row.querySelector('.rss-rule-end')?.value || '22:00',
                interval_minutes: parseInt(row.querySelector('.rss-rule-interval')?.value, 10) || 60,
            }));
        };

        const applySubState = (subsData, settingsData) => {
            sub = (subsData.subscriptions || []).find(s => s.fakeid === fakeid);
            isSubscribed = sub ? !!sub.enabled : false;
            interval = sub ? (parseInt(sub.interval_minutes, 10) || interval) : interval;
            scheduleEnabled = !!(sub && sub.schedule_enabled);
            if (Array.isArray(sub?.interval_schedules)) {
                intervalSchedules = sub.interval_schedules.map(r => ({
                    start: r.start || '08:00',
                    end: r.end === '24:00' ? '00:00' : (r.end || '22:00'),
                    interval_minutes: parseInt(r.interval_minutes, 10) || 60,
                }));
            }
            if (settingsData) {
                globalUploadEnabled = !!settingsData.rss_upload_enabled;
                globalScheduleEnabled = !!(
                    settingsData.rss_interval_schedules_enabled
                    && Array.isArray(settingsData.rss_interval_schedules)
                    && settingsData.rss_interval_schedules.length > 0
                );
            }
        };

        const formatEffectiveStatus = (subObj) => {
            const effMin = subObj?.effective_interval_minutes || interval;
            const source = subObj?.effective_schedule_source || 'default';
            const slot = subObj?.effective_schedule_slot;
            const rangeText = this.formatRssIntervalRange(effMin);
            if (source === 'subscription' && slot) {
                return `${rangeText}（当前命中 ${escapeHtml(slot.start)}-${escapeHtml(slot.end)}）`;
            }
            if (source === 'global' && slot) {
                return `${rangeText}（全局时段 ${escapeHtml(slot.start)}-${escapeHtml(slot.end)}）`;
            }
            return `${rangeText}（默认间隔）`;
        };

        // Render modal shell ONCE — subsequent toggles animate smoothly without recreating dialog DOM
        overlay.innerHTML = `
            <div class="modal-dialog" style="max-width: 600px;">
                <div class="modal-header">
                    <h3 class="modal-title">📡 RSS 订阅 — ${escapeHtml(nickname)}</h3>
                    <button class="modal-close" id="rss-modal-close-btn">&times;</button>
                </div>
                <div class="modal-body">
                    <!-- Switch toggle -->
                    <div class="switch-group" style="margin-bottom: var(--spacing-md);">
                        <div class="switch-label">
                            <span class="label-title">自动订阅抓取</span>
                            <span class="label-desc">开启后系统后台随机间隔抓取该公众号最新文章</span>
                        </div>
                        <label class="switch">
                            <input type="checkbox" id="rss-enable-checkbox" ${isSubscribed ? 'checked' : ''}>
                            <span class="switch-slider"></span>
                        </label>
                    </div>

                    <!-- Interval & schedule settings (smooth collapsible panel) -->
                    <div id="rss-interval-container" class="collapsible-panel ${isSubscribed ? 'is-open' : ''}">
                        <div class="collapsible-inner">
                            <div style="padding-bottom: var(--spacing-md);">
                                <label style="display: block; font-size: 0.85rem; font-weight: 500; margin-bottom: 6px; color: var(--text-primary);">
                                    默认抓取间隔
                                </label>
                                <select class="form-input" id="rss-interval-select" style="width: 100%;">
                                    ${buildIntervalOptions(interval, false)}
                                </select>
                                <div id="rss-default-interval-hint" style="display: ${(scheduleEnabled || globalScheduleEnabled) ? 'block' : 'none'}; font-size: 0.76rem; color: var(--text-muted); margin-top: 4px;">
                                    未命中下方任何时段时按此默认间隔抓取
                                </div>

                                <div class="switch-group" style="margin-top: var(--spacing-md); padding-top: var(--spacing-sm); border-top: 1px dashed var(--border-color);">
                                    <div class="switch-label">
                                        <span class="label-title" style="font-size: 0.86rem;">启用分时间段抓取间隔</span>
                                        <span class="label-desc">按时段分别设置快/慢抓取频率，支持跨午夜如 22:00-08:00</span>
                                    </div>
                                    <label class="switch">
                                        <input type="checkbox" id="rss-schedule-enabled-checkbox" ${scheduleEnabled ? 'checked' : ''}>
                                        <span class="switch-slider"></span>
                                    </label>
                                </div>
                                <div id="rss-global-schedule-hint" style="display: ${(!scheduleEnabled && globalScheduleEnabled) ? 'block' : 'none'}; font-size: 0.76rem; color: var(--text-muted); margin-top: 4px;">
                                    当前使用系统设置中的全局分时段规则；开启上方开关可为此公众号单独配置。
                                </div>

                                <div id="rss-schedule-panel" class="collapsible-panel ${scheduleEnabled ? 'is-open' : ''}">
                                    <div class="collapsible-inner">
                                        <div style="margin-top: 10px; padding: 10px; border: 1px solid var(--border-color); border-radius: var(--radius-md); background: var(--bg-glass);">
                                            <div style="display: flex; flex-wrap: wrap; gap: 6px; align-items: center; margin-bottom: 8px;">
                                                <span style="font-size: 0.78rem; color: var(--text-muted);">快捷模板：</span>
                                                <button type="button" class="btn btn-secondary btn-sm" id="rss-preset-day-night" style="padding: 2px 8px; font-size: 0.74rem;">白天快 / 夜间慢</button>
                                                <button type="button" class="btn btn-secondary btn-sm" id="rss-preset-work-hours" style="padding: 2px 8px; font-size: 0.74rem;">上班时段快速</button>
                                            </div>
                                            <div id="rss-schedule-rows" style="display: flex; flex-direction: column; gap: 8px;"></div>
                                            <div style="display: flex; justify-content: space-between; align-items: center; gap: 8px; margin-top: 10px;">
                                                <button type="button" class="btn btn-secondary btn-sm" id="rss-add-rule-btn">+ 添加时间段</button>
                                                <button type="button" class="btn btn-primary btn-sm" id="rss-save-schedule-btn">💾 保存分时段设置</button>
                                            </div>
                                        </div>
                                    </div>
                                </div>
                            </div>
                        </div>
                    </div>

                    <!-- Status Section -->
                    <div id="rss-status-container"></div>

                    <hr style="border: 0; border-top: 1px solid var(--border-color); margin: var(--spacing-lg) 0;">

                    <!-- RSS Feed URL -->
                    <label style="display: block; font-size: 0.85rem; font-weight: 500; margin-bottom: 6px; color: var(--text-primary);">
                        RSS Feed 地址
                    </label>
                    <div style="display: flex; gap: var(--spacing-sm); align-items: center;">
                        <input type="text" class="form-input" value="${escapeHtml(rssUrl)}" readonly id="rss-url-input"
                               style="flex: 1; font-size: 0.82rem; font-family: monospace; cursor: text;"
                               onclick="this.select()">
                        <button class="btn btn-primary" id="rss-copy-btn" style="white-space: nowrap;">
                            📋 复制
                        </button>
                    </div>
                </div>
                <div class="modal-footer" style="margin-top: var(--spacing-lg);">
                    <a href="${escapeHtml(rssUrl)}" target="_blank" class="btn" style="font-size: 0.85rem;">🔗 在浏览器中预览</a>
                    <button class="btn" id="rss-modal-close-btn2">关闭</button>
                </div>
            </div>
        `;

        const checkbox = overlay.querySelector('#rss-enable-checkbox');
        const intervalContainer = overlay.querySelector('#rss-interval-container');
        const intervalSelect = overlay.querySelector('#rss-interval-select');
        const scheduleCheckbox = overlay.querySelector('#rss-schedule-enabled-checkbox');
        const schedulePanel = overlay.querySelector('#rss-schedule-panel');
        const scheduleRowsEl = overlay.querySelector('#rss-schedule-rows');
        const defaultIntervalHint = overlay.querySelector('#rss-default-interval-hint');
        const globalScheduleHint = overlay.querySelector('#rss-global-schedule-hint');
        const statusContainer = overlay.querySelector('#rss-status-container');

        const syncHints = () => {
            if (defaultIntervalHint) {
                defaultIntervalHint.style.display = (scheduleEnabled || globalScheduleEnabled) ? 'block' : 'none';
            }
            if (globalScheduleHint) {
                globalScheduleHint.style.display = (!scheduleEnabled && globalScheduleEnabled) ? 'block' : 'none';
            }
        };

        const renderScheduleRows = () => {
            if (!scheduleRowsEl) return;
            if (!intervalSchedules.length) {
                scheduleRowsEl.innerHTML = '<div style="font-size: 0.78rem; color: var(--text-muted);">暂无时间段，点击下方添加</div>';
                return;
            }
            scheduleRowsEl.innerHTML = intervalSchedules.map((rule, idx) => `
                <div class="rss-schedule-row" data-idx="${idx}" style="display: flex; align-items: center; gap: 6px; flex-wrap: wrap;">
                    <input type="time" class="form-input rss-rule-start" value="${escapeHtml(rule.start || '08:00')}" style="width: 108px; padding: 4px 6px; font-size: 0.82rem;">
                    <span style="color: var(--text-muted); font-size: 0.82rem;">至</span>
                    <input type="time" class="form-input rss-rule-end" value="${escapeHtml(rule.end || '22:00')}" style="width: 108px; padding: 4px 6px; font-size: 0.82rem;">
                    <select class="form-input rss-rule-interval" style="flex: 1; min-width: 155px; padding: 4px 6px; font-size: 0.82rem;">
                        ${buildIntervalOptions(rule.interval_minutes, true)}
                    </select>
                    <button type="button" class="btn btn-secondary btn-sm rss-rule-remove-btn" data-idx="${idx}" style="padding: 4px 8px; font-size: 0.78rem;" title="删除该时间段">✕</button>
                </div>
            `).join('');
        };

        const renderStatusSection = () => {
            if (!statusContainer) return;
            statusContainer.innerHTML = isSubscribed ? `
                <div style="margin-top: var(--spacing-md); padding: var(--spacing-sm) var(--spacing-md); background: rgba(255, 152, 0, 0.05); border-radius: var(--radius-md); border: 1px solid var(--border-color); font-size: 0.82rem;">
                    <div style="display: flex; justify-content: space-between; margin-bottom: 6px;">
                        <span style="color: var(--text-muted);">订阅状态：</span>
                        <span style="font-weight: 600; color: ${sub?.last_error ? 'var(--error)' : 'var(--success, #4caf50)'};">
                            ${sub?.last_error ? `⚠️ 异常 (${escapeHtml(sub.last_error)})` : '🟢 运行中'}
                        </span>
                    </div>
                    <div style="display: flex; justify-content: space-between; margin-bottom: 6px; gap: 8px;">
                        <span style="color: var(--text-muted); white-space: nowrap;">当前生效间隔：</span>
                        <span style="text-align: right; font-weight: 500;">${formatEffectiveStatus(sub)}</span>
                    </div>
                    <div style="display: flex; justify-content: space-between; margin-bottom: 6px;">
                        <span style="color: var(--text-muted);">默认抓取间隔：</span>
                        <span>${this.formatRssIntervalRange(interval)}</span>
                    </div>
                    <div style="display: flex; justify-content: space-between; margin-bottom: 6px;">
                        <span style="color: var(--text-muted);">上次抓取：</span>
                        <span>${sub?.last_fetch_time ? new Date(sub.last_fetch_time * 1000).toLocaleString() : '暂无'}</span>
                    </div>
                    <div style="display: flex; justify-content: space-between; margin-bottom: 6px;">
                        <span style="color: var(--text-muted);">下次预计：</span>
                        <span>${sub?.next_fetch_time ? new Date(sub.next_fetch_time * 1000).toLocaleString() : '等待调度'}</span>
                    </div>
                    <div style="display: flex; justify-content: space-between; margin-bottom: 6px;">
                        <span style="color: var(--text-muted);">上次新增：</span>
                        <span>${sub?.last_fetch_count !== undefined ? sub.last_fetch_count + ' 篇' : '暂无'}</span>
                    </div>
                    <div style="display: flex; justify-content: space-between; margin-bottom: 6px;">
                        <span style="color: var(--text-muted);">上传状态：</span>
                        <span style="font-weight: 600; color: ${globalUploadEnabled && (sub?.pending_upload_count || 0) > 0 ? 'var(--badge-warning-color)' : (globalUploadEnabled ? 'var(--success, #4caf50)' : 'var(--text-muted)')};">
                            ${this.formatRssUploadStatus(sub, globalUploadEnabled)}
                        </span>
                    </div>
                    <div style="display: flex; justify-content: space-between; margin-bottom: 6px;">
                        <span style="color: var(--text-muted);">上次上传：</span>
                        <span>${sub?.last_upload_time ? new Date(sub.last_upload_time * 1000).toLocaleString() : '暂无'}</span>
                    </div>
                    ${globalUploadEnabled && (sub?.quarantined_count || 0) > 0 ? `
                    <div style="display: flex; justify-content: space-between; margin-bottom: 6px;">
                        <span style="color: var(--text-muted);">已隔离：</span>
                        <span style="font-weight: 600; color: var(--error);">⛔ ${sub.quarantined_count} 篇（多次上传失败，已跳过）</span>
                    </div>` : ''}
                    ${sub?.last_upload_error ? `
                    <div style="display: flex; justify-content: space-between; margin-bottom: 6px;">
                        <span style="color: var(--text-muted);">上传错误：</span>
                        <span style="color: var(--error); max-width: 60%; text-align: right; word-break: break-all;">${escapeHtml(sub.last_upload_error)}</span>
                    </div>` : ''}
                    <div style="display: flex; gap: 8px; justify-content: flex-end; margin-top: 8px;">
                        ${globalUploadEnabled ? `<button class="btn btn-sm" style="background: rgba(7, 193, 96, 0.12); color: #07c160; border: 1px solid rgba(7, 193, 96, 0.25);" id="rss-force-upload-btn">📤 上传历史文章</button>` : ''}
                        ${globalUploadEnabled ? `<button class="btn btn-secondary btn-sm" id="rss-upload-log-btn" style="padding: 3px 10px; font-size: 0.75rem;">📋 上传日志</button>` : ''}
                        <button class="btn btn-secondary btn-sm" id="rss-refresh-status-btn" style="padding: 3px 10px; font-size: 0.75rem;">刷新状态</button>
                    </div>
                    <div id="rss-upload-log-panel" class="collapsible-panel">
                        <div class="collapsible-inner">
                            <div id="rss-upload-log-inner" style="margin-top: 8px; max-height: 180px; overflow-y: auto; border-top: 1px solid var(--border-color); padding-top: 6px;"></div>
                        </div>
                    </div>
                    <div style="display: flex; justify-content: space-between; margin-top: 6px;">
                        <span style="color: var(--text-muted);">累计抓取：</span>
                        <span>${sub?.total_articles || 0} 篇</span>
                    </div>
                </div>
            ` : `
                <div style="margin-top: var(--spacing-md); padding: var(--spacing-sm) var(--spacing-md); background: var(--bg-glass); border-radius: var(--radius-md); border: 1px solid var(--border-color); font-size: 0.82rem;">
                    <p style="color: var(--text-muted); margin: 0; text-align: center;">
                        💡 开启自动订阅后，系统会随机间隔抓取该公众号最新文章并更新到 RSS。
                    </p>
                </div>
            `;

            const refreshStatusBtn = statusContainer.querySelector('#rss-refresh-status-btn');
            if (refreshStatusBtn) {
                refreshStatusBtn.addEventListener('click', async () => {
                    const [subsData, settingsData] = await Promise.all([
                        API.accounts.rssSubscriptions(),
                        API.settings.get(),
                    ]);
                    applySubState(subsData, settingsData);
                    if (checkbox) checkbox.checked = isSubscribed;
                    if (intervalSelect) intervalSelect.value = String(interval);
                    if (scheduleCheckbox) scheduleCheckbox.checked = scheduleEnabled;
                    intervalContainer.classList.toggle('is-open', isSubscribed);
                    schedulePanel.classList.toggle('is-open', scheduleEnabled);
                    renderScheduleRows();
                    syncHints();
                    renderStatusSection();
                });
            }

            const forceUploadBtn = statusContainer.querySelector('#rss-force-upload-btn');
            if (forceUploadBtn) {
                forceUploadBtn.addEventListener('click', async () => {
                    forceUploadBtn.disabled = true;
                    forceUploadBtn.textContent = '⏳ 上传中...';
                    try {
                        const res = await API.accounts.rssForceUpload(fakeid);
                        if (res.success) {
                            Toast.success(res.count > 0 ? `上传成功 ${res.count} 篇` : '没有待上传的文章');
                        } else {
                            const q = res.quarantined ? `，${res.quarantined} 篇已隔离` : '';
                            Toast.warning((res.error || '上传失败') + q);
                        }
                    } catch (err) {
                        Toast.error('上传请求失败');
                    }
                    const [subsData, settingsData] = await Promise.all([
                        API.accounts.rssSubscriptions(),
                        API.settings.get(),
                    ]);
                    applySubState(subsData, settingsData);
                    syncHints();
                    renderStatusSection();
                });
            }

            const uploadLogBtn = statusContainer.querySelector('#rss-upload-log-btn');
            const uploadLogPanel = statusContainer.querySelector('#rss-upload-log-panel');
            const uploadLogInner = statusContainer.querySelector('#rss-upload-log-inner');
            if (uploadLogBtn && uploadLogPanel && uploadLogInner) {
                uploadLogBtn.addEventListener('click', async () => {
                    if (uploadLogPanel.classList.contains('is-open')) {
                        uploadLogPanel.classList.remove('is-open');
                        return;
                    }
                    uploadLogInner.innerHTML = '<div style="color: var(--text-muted); text-align: center; padding: 8px;">加载中...</div>';
                    uploadLogPanel.classList.add('is-open');
                    try {
                        const res = await API.accounts.rssUploadLog(nickname, 20);
                        const log = res.logs || res.log || [];
                        if (!log.length) {
                            uploadLogInner.innerHTML = '<div style="color: var(--text-muted); text-align: center; padding: 8px;">暂无上传记录</div>';
                            return;
                        }
                        uploadLogInner.innerHTML = log.map(r => {
                            const t = r.time ? new Date(r.time * 1000).toLocaleString() : '';
                            const trig = r.trigger === 'manual' ? '手动' : '自动';
                            const ok = r.success;
                            const stat = `<span style="color: var(--success, #4caf50);">✓${r.succeeded || 0}</span>` +
                                ((r.failed || 0) > 0 ? ` <span style="color: var(--error);">✗${r.failed}</span>` : '') +
                                ((r.quarantined || 0) > 0 ? ` <span style="color: var(--error);">⛔${r.quarantined}</span>` : '');
                            return `<div style="display: flex; justify-content: space-between; gap: 8px; padding: 4px 0; border-bottom: 1px dashed var(--border-color); font-size: 0.78rem;">
                                <span style="color: var(--text-muted);">${t} · ${trig}</span>
                                <span>${stat}</span>
                            </div>` + (r.error && !ok ? `<div style="color: var(--error); font-size: 0.72rem; padding: 0 0 4px;">${escapeHtml(r.error)}</div>` : '');
                        }).join('');
                    } catch (err) {
                        uploadLogInner.innerHTML = '<div style="color: var(--error); text-align: center; padding: 8px;">加载日志失败</div>';
                    }
                });
            }
        };

        renderScheduleRows();
        renderStatusSection();
        syncHints();

        let isClosing = false;
        const onKeyDown = (e) => {
            if (e.key === 'Escape') closeModal();
        };
        const closeModal = () => {
            if (isClosing) return;
            isClosing = true;
            document.removeEventListener('keydown', onKeyDown);
            overlay.classList.add('closing');
            setTimeout(() => {
                overlay.remove();
            }, 185);
        };
        document.addEventListener('keydown', onKeyDown);

        // Bind static shell listeners ONCE
        overlay.querySelector('#rss-modal-close-btn').addEventListener('click', closeModal);
        overlay.querySelector('#rss-modal-close-btn2').addEventListener('click', closeModal);
        overlay.querySelector('#rss-copy-btn').addEventListener('click', () => AccountsPage.copyRssUrl());
        overlay.addEventListener('click', (e) => {
            if (e.target === overlay) closeModal();
        });

        checkbox.addEventListener('change', async (e) => {
            const checked = e.target.checked;
            intervalContainer.classList.toggle('is-open', checked);
            checkbox.disabled = true;
            try {
                if (checked) {
                    syncScheduleRowsFromDom();
                    const selectedInterval = parseInt(intervalSelect.value, 10) || 60;
                    Toast.info('正在开启自动订阅...');
                    const res = await API.accounts.rssSubscribe(fakeid, {
                        interval_minutes: selectedInterval,
                        schedule_enabled: scheduleEnabled,
                        interval_schedules: intervalSchedules,
                    });
                    Toast.success(res.message || `已开启 RSS 自动抓取：${nickname}`);
                    const subsData = await API.accounts.rssSubscriptions();
                    applySubState(subsData, null);
                    if (scheduleCheckbox) scheduleCheckbox.checked = scheduleEnabled;
                    schedulePanel.classList.toggle('is-open', scheduleEnabled);
                    syncHints();
                    renderStatusSection();
                } else {
                    Toast.info('正在关闭自动订阅...');
                    await API.accounts.rssUnsubscribe(fakeid);
                    sub = null;
                    isSubscribed = false;
                    Toast.success(`已取消 RSS 自动抓取：${nickname}`);
                    renderStatusSection();
                }
            } catch (err) {
                e.target.checked = !checked;
                isSubscribed = !checked;
                intervalContainer.classList.toggle('is-open', !checked);
                renderStatusSection();
            } finally {
                checkbox.disabled = false;
            }
        });

        intervalSelect.addEventListener('change', async (e) => {
            const selectedInterval = parseInt(e.target.value, 10) || 60;
            try {
                syncScheduleRowsFromDom();
                Toast.info('正在保存时间间隔...');
                const res = await API.accounts.rssSubscribe(fakeid, {
                    interval_minutes: selectedInterval,
                    schedule_enabled: scheduleEnabled,
                    interval_schedules: intervalSchedules,
                });
                const subsData = await API.accounts.rssSubscriptions();
                applySubState(subsData, null);
                interval = selectedInterval;
                const intervalText = this.formatRssIntervalRange(selectedInterval);
                const suffix = res.immediate_fetch === false ? '，当前不在采集时间段内' : '';
                Toast.success(`默认抓取间隔已更新为 ${intervalText}${suffix}`);
                syncHints();
                renderStatusSection();
            } catch (err) {
                intervalSelect.value = String(interval);
            }
        });

        if (scheduleCheckbox) {
            scheduleCheckbox.addEventListener('change', async (e) => {
                syncScheduleRowsFromDom();
                const checked = e.target.checked;
                if (checked) {
                    scheduleEnabled = true;
                    if (intervalSchedules.length === 0) {
                        intervalSchedules = defaultSchedulePreset();
                        renderScheduleRows();
                    }
                    schedulePanel.classList.add('is-open');
                    syncHints();
                } else {
                    scheduleEnabled = false;
                    schedulePanel.classList.remove('is-open');
                    syncHints();
                    scheduleCheckbox.disabled = true;
                    try {
                        Toast.info('正在关闭分时间段配置...');
                        await API.accounts.rssSubscribe(fakeid, {
                            interval_minutes: interval,
                            schedule_enabled: false,
                            interval_schedules: intervalSchedules,
                        });
                        const subsData = await API.accounts.rssSubscriptions();
                        applySubState(subsData, null);
                        Toast.success('已关闭自定义分时间段配置');
                        syncHints();
                        renderStatusSection();
                    } catch (err) {
                        scheduleEnabled = true;
                        e.target.checked = true;
                        schedulePanel.classList.add('is-open');
                        syncHints();
                    } finally {
                        scheduleCheckbox.disabled = false;
                    }
                }
            });
        }

        overlay.querySelector('#rss-preset-day-night')?.addEventListener('click', () => {
            intervalSchedules = defaultSchedulePreset();
            renderScheduleRows();
        });

        overlay.querySelector('#rss-preset-work-hours')?.addEventListener('click', () => {
            intervalSchedules = [
                { start: '09:00', end: '18:00', interval_minutes: 10 },
                { start: '18:00', end: '09:00', interval_minutes: 120 },
            ];
            renderScheduleRows();
        });

        overlay.querySelector('#rss-add-rule-btn')?.addEventListener('click', () => {
            syncScheduleRowsFromDom();
            if (intervalSchedules.length >= 12) {
                Toast.warning('最多支持配置 12 个时间段');
                return;
            }
            intervalSchedules.push({ start: '08:00', end: '22:00', interval_minutes: 30 });
            renderScheduleRows();
        });

        scheduleRowsEl?.addEventListener('click', (e) => {
            const btn = e.target.closest('.rss-rule-remove-btn');
            if (!btn) return;
            syncScheduleRowsFromDom();
            const idx = parseInt(btn.dataset.idx, 10);
            if (!isNaN(idx)) {
                intervalSchedules.splice(idx, 1);
                renderScheduleRows();
            }
        });

        overlay.querySelector('#rss-save-schedule-btn')?.addEventListener('click', async () => {
            syncScheduleRowsFromDom();
            const invalid = intervalSchedules.some(r => !r.start || !r.end || r.start === r.end);
            if (invalid) {
                Toast.warning('请确保每条时间段的开始和结束时间完整且不相同');
                return;
            }
            if (intervalSchedules.length === 0) {
                Toast.warning('请至少保留一条时间段规则，或关闭分时间段开关');
                return;
            }
            try {
                Toast.info('正在保存分时间段设置...');
                await API.accounts.rssSubscribe(fakeid, {
                    interval_minutes: interval,
                    schedule_enabled: true,
                    interval_schedules: intervalSchedules,
                });
                const subsData = await API.accounts.rssSubscriptions();
                applySubState(subsData, null);
                Toast.success('分时间段抓取设置已保存');
                syncHints();
                renderStatusSection();
            } catch (err) {
                // error handled by API wrapper
            }
        });
    },

    async copyRssUrl() {
        const input = document.getElementById('rss-url-input');
        if (!input) return;
        try {
            await navigator.clipboard.writeText(input.value);
            const btn = document.getElementById('rss-copy-btn');
            if (btn) {
                btn.textContent = '✅ 已复制';
                setTimeout(() => { btn.textContent = '📋 复制'; }, 2000);
            }
            Toast.success('RSS 地址已复制到剪贴板');
        } catch {
            // Fallback for older browsers
            input.select();
            document.execCommand('copy');
            Toast.success('RSS 地址已复制');
        }
    },

    getRssIntervalRange(intervalMinutes) {
        const interval = Math.max(1, parseInt(intervalMinutes, 10) || 60);
        const jitter = Math.max(1, Math.round(interval * 0.25));
        return {
            min: Math.max(1, interval - jitter),
            max: interval + jitter,
        };
    },

    formatRssDuration(minutes) {
        if (minutes < 60) return `${minutes} 分钟`;
        const hours = minutes / 60;
        return `${Number.isInteger(hours) ? hours : Number(hours.toFixed(1))} 小时`;
    },

    formatRssIntervalOption(intervalMinutes, isRule = false) {
        const m = Math.max(1, parseInt(intervalMinutes, 10) || 60);
        const range = this.formatRssIntervalRange(m);
        const base = `每 ${this.formatRssDuration(m)} (${range})`;
        if (m <= 15) return `⚡ ${base}`;
        if (m === 60 && !isRule) return `${base} (推荐)`;
        return base;
    },

    formatRssIntervalRange(intervalMinutes) {
        const range = this.getRssIntervalRange(intervalMinutes);
        if (range.max <= 180) {
            return `约 ${range.min}-${range.max} 分钟随机`;
        }
        return `约 ${this.formatRssDuration(range.min)} - ${this.formatRssDuration(range.max)} 随机`;
    },

    formatRssUploadStatus(sub, globalUploadEnabled) {
        if (!globalUploadEnabled) {
            return '已关闭';
        }
        const pending = sub ? (sub.pending_upload_count || 0) : 0;
        if (pending > 0) return `${pending} 篇待上传`;
        if (sub?.last_upload_error) return '上次上传失败';
        return '✅ 已全部上传';
    },
};
