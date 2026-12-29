/**
 * 微信视频号扫码登录（元宝 Cookie 获取）页面组件
 */
const ChannelsLoginPage = {
    cookiePollTimer: null,
    settings: {},
    lastProxyStatus: null,

    render() {
        return `
            <div class="page-header animate-fade-in">
                <h2 class="page-title">扫码登录</h2>
                <p class="page-description">通过微信扫码登录腾讯元宝，自动截获核心 Cookie，开启 100% 本地免封锁、免云端中转的高清微信视频号解析下载功能。</p>
            </div>

            <div class="grid grid-2 animate-fade-in" style="gap: var(--spacing-lg);">
                <!-- 登录引导卡片 -->
                <div class="card">
                    <div class="card-header">
                        <h3 class="card-title">🔑 扫码登录腾讯元宝</h3>
                    </div>
                    <div class="card-body" style="padding: 0 var(--spacing-md) var(--spacing-md); display: flex; flex-direction: column; gap: var(--spacing-md);">
                        <div style="background: rgba(7, 193, 96, 0.05); border: 1px solid rgba(7, 193, 96, 0.15); border-radius: 12px; padding: var(--spacing-md); margin-top: var(--spacing-md);">
                            <h4 style="margin: 0 0 var(--spacing-xs); font-size: 0.95rem; color: var(--primary); font-weight: 600;">💡 微信扫码登录说明</h4>
                            <p style="font-size: 0.85rem; line-height: 1.6; color: var(--text-primary); margin: 0;">
                                微信视频号数据经过高度加密。<strong>腾讯元宝 (Yuanbao)</strong> 是腾讯推出的 AI 助手，网页端支持直接读取未加密的视频号直链。
                                <br><br>
                                点击下方按钮后，本软件将在您的电脑本地拉起一个真实的 Chrome 浏览器。您只需在弹出的窗口中完成微信扫码登录并进入元宝页面，系统便会<strong>自动截获</strong>登录 Cookie 并安全保存在本地，全程 100% 安全私密。
                            </p>
                        </div>

                        <div class="form-group" style="margin-top: var(--spacing-sm);">
                            <label class="form-label" style="font-weight: 600; color: var(--text-primary);">当前元宝联通状态</label>
                            <div style="display: flex; align-items: center; gap: var(--spacing-md); margin-top: var(--spacing-xs);">
                                <span class="badge" id="yb-login-status-badge" style="padding: 8px 16px; border-radius: 12px; font-size: 0.85rem; font-weight: 500;">
                                    检测中...
                                </span>
                                <button class="btn btn-primary" id="btn-yb-capture-cookie" onclick="ChannelsLoginPage.startCookieAcquisition()" style="padding: 10px 20px; font-size: 0.9rem; font-weight: 500; display: flex; align-items: center; gap: 8px; border-radius: 8px;">
                                    🚀 自动扫码登录获取
                                </button>
                            </div>
                        </div>

                        <div class="form-hint" style="margin-top: -8px; line-height: 1.4;">
                            * 提示：如果启动失败，请确保电脑上已安装 Google Chrome 浏览器。
                        </div>
                    </div>
                </div>

                <!-- Cookie 管理卡片 -->
                <div class="card">
                    <div class="card-header">
                        <h3 class="card-title">⚙️ 腾讯元宝 Cookie 凭证 (hy_token)</h3>
                    </div>
                    <div class="card-body" style="padding: 0 var(--spacing-md) var(--spacing-md); display: flex; flex-direction: column; gap: var(--spacing-md);">
                        <div class="form-group" style="margin-top: var(--spacing-md);">
                            <label class="form-label" style="color: var(--text-primary); font-weight: 500;">元宝 Web 端 Cookie 字符串</label>
                            <textarea id="yb-cookie-textarea" class="form-input" style="height: 125px; font-family: monospace; font-size: 0.85rem; resize: vertical; border-radius: 8px;" placeholder="点击左侧自动获取，或在此直接粘贴元宝 Cookie 字符串..."></textarea>
                            <div class="form-hint" style="margin-top: 6px;">配置 Cookie 后，网址下载将跳过公共解析服务器，直接由您本地发起安全的微信视频号解密抓取。</div>
                        </div>

                        <div style="display: flex; gap: var(--spacing-sm); justify-content: flex-end; margin-top: var(--spacing-xs);">
                            <button class="btn btn-secondary" onclick="ChannelsLoginPage.clearCookie()" style="padding: 8px 16px; border-radius: 8px;">清空凭证</button>
                            <button class="btn btn-primary" onclick="ChannelsLoginPage.saveCookie()" style="padding: 8px 20px; border-radius: 8px;">💾 保存凭证</button>
                        </div>
                    </div>
                </div>
            </div>

            <!-- 同步助手 & 拦截代理设置 (证书注入 JS 方式) -->
            <div class="card animate-fade-in" style="margin-top: var(--spacing-lg); border: 1px solid rgba(7, 193, 96, 0.15); background: linear-gradient(135deg, var(--bg-card) 0%, rgba(7, 193, 96, 0.03) 100%);">
                <div class="card-header" style="display: flex; justify-content: space-between; align-items: center; padding-bottom: var(--spacing-sm); border-bottom: 1px solid rgba(7, 193, 96, 0.1);">
                    <h3 class="card-title" style="margin: 0; color: var(--primary); display: flex; align-items: center; gap: 8px;">
                        🔒 微信极速同步助手 <span class="badge" id="proxy-status-badge" style="font-size: 0.75rem; border-radius: 20px; padding: 2px 8px; font-weight: 600;">检测中...</span>
                    </h3>
                    <div style="font-size: 0.85rem; color: var(--text-muted); display: flex; gap: 10px; align-items: center; flex-wrap: wrap;">
                        <select id="proxy-mode-select" class="form-select" onchange="ChannelsLoginPage.changeProxyMode(this.value)" style="padding: 4px 10px; font-size: 0.78rem; width: auto; min-width: 190px;" title="选择使用系统代理或仅监听本地端口配合微信内置代理">
                            <option value="system">代理模式：系统代理（自动）</option>
                            <option value="manual">代理模式：微信内置代理（不改系统）</option>
                        </select>
                        <span id="cert-status-badge" style="display: flex; align-items: center; gap: 4px;">CA 证书: <strong style="color: #ff9900;">检测中</strong></span>
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsLoginPage.checkProxyStatus()" style="padding: 4px 10px; font-size: 0.78rem;">🔄 刷新诊断</button>
                        <button class="btn btn-secondary btn-sm" onclick="Router.navigate('channels_hub')" style="padding: 4px 10px; font-size: 0.78rem;">📥 采集与队列</button>
                    </div>
                </div>
                
                <div style="padding: var(--spacing-md) var(--spacing-md) 0;">
                    <div class="ch-diag-grid" id="channels-diag-grid">
                        <div class="ch-diag-item"><span class="ch-dot idle"></span><div class="ch-diag-body"><div class="ch-diag-label">同步代理</div><div class="ch-diag-value">检测中...</div></div></div>
                    </div>
                </div>

                <div style="padding: var(--spacing-md); display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: var(--spacing-md);">
                    <div style="flex: 1; min-width: 300px;">
                        <p style="font-size: 0.9rem; margin: 0 0 8px 0; color: var(--text-primary); font-weight: 500;">
                            通过系统代理拦截并注入辅助脚本，在微信 PC 客户端内自动完成作者全部作品的一键同步。
                        </p>
                        <div style="font-size: 0.8rem; color: var(--text-muted); line-height: 1.5;">
                            1. 点击“启动助手”并允许添加/信任本地 CA 根证书。<br>
                            2. 启动后，在 PC/Mac 微信中打开任意视频号作者的个人主页。<br>
                            3. 微信页面内会自动浮现【同步作品】（同步当前作者作品到系统）按钮，点击即可极速同步！<br>
                            <span style="color: var(--text-secondary);">提示：新版微信（4.2.x）如未看到按钮，请先彻底退出微信（macOS 按 Command+Q）并重新打开微信以清除旧 LiteApp 缓存。</span>
                        </div>
                    </div>
                    
                    <div style="display: flex; gap: var(--spacing-sm); flex-wrap: wrap; align-items: center;">
                        <button class="btn btn-secondary" id="btn-install-cert" onclick="ChannelsLoginPage.installCert()" style="font-size: 0.85rem; padding: 10px 16px; display: flex; align-items: center; gap: 6px;">
                            🛡️ 一键安装证书
                        </button>
                        <button class="btn btn-secondary" id="btn-uninstall-cert" onclick="ChannelsLoginPage.uninstallCert()" style="font-size: 0.85rem; padding: 10px 16px; display: none; align-items: center; gap: 6px;">
                            🗑️ 一键卸载证书
                        </button>
                        <button class="btn btn-primary" id="btn-toggle-proxy" onclick="ChannelsLoginPage.toggleProxy()" style="min-width: 140px; font-weight: 600; padding: 10px 20px;">
                            🚀 启动同步助手
                        </button>
                        <button class="btn btn-secondary" onclick="ChannelsLoginPage.clearWechatCache()" id="btn-clear-cache" title="解决视频号页面打不开或 API 未初始化" style="font-size: 0.85rem; padding: 10px 14px; color: var(--error, #e53e3e); border-color: rgba(229, 62, 62, 0.3); display: flex; align-items: center; gap: 6px;">
                            🧹 清理缓存
                        </button>
                        <button class="btn btn-secondary" onclick="ChannelsLoginPage.disableLiteAppConfig()" id="btn-disable-liteapp" title="关闭微信 4.2.x 视频号 LiteApp 灰度开关 (handleFinder=false)" style="font-size: 0.85rem; padding: 10px 14px; display: flex; align-items: center; gap: 6px;">
                            🔧 关闭 LiteApp 灰度
                        </button>
                        <button class="btn btn-secondary" onclick="ChannelsLoginPage.restoreLiteAppConfig()" id="btn-restore-liteapp" title="恢复 engineConfig.json 原始备份" style="font-size: 0.85rem; padding: 10px 14px; display: none; align-items: center; gap: 6px;">
                            ↩️ 恢复 LiteApp 配置
                        </button>
                        <button class="btn btn-secondary" onclick="ChannelsLoginPage.showMissingButtonGuide()" id="btn-missing-btn-guide" title="新版微信看不到「同步作品」按钮排查步骤" style="font-size: 0.85rem; padding: 10px 14px; display: flex; align-items: center; gap: 6px;">
                            ❓ 没看到同步按钮？
                        </button>
                    </div>
                </div>
                <div id="manual-proxy-guide" style="display:none;margin:0 var(--spacing-md) var(--spacing-md);padding:10px 14px;border-radius:8px;font-size:0.84rem;line-height:1.55;background:rgba(49,130,206,0.08);border:1px solid rgba(49,130,206,0.28);color:var(--text-primary);"></div>
                <div id="liteapp-config-banner" style="display:none;margin:0 var(--spacing-md) var(--spacing-md);padding:10px 14px;border-radius:8px;font-size:0.84rem;line-height:1.55;"></div>
            </div>
        `;
    },

    async init() {
        await this.loadSettings();
        await this.checkProxyStatus();
    },

    destroy() {
        if (this.cookiePollTimer) {
            clearInterval(this.cookiePollTimer);
            this.cookiePollTimer = null;
        }
    },

    async loadSettings() {
        try {
            const data = await API.settings.get();
            this.settings = data;
            this.updateUI(data);
        } catch (err) {
            Toast.error('加载腾讯元宝配置失败');
        }
    },

    updateUI(data) {
        const textarea = document.getElementById('yb-cookie-textarea');
        if (textarea) {
            textarea.value = data.yuanbao_cookie || '';
        }

        const badge = document.getElementById('yb-login-status-badge');
        if (badge) {
            if (data.yuanbao_cookie && data.yuanbao_cookie.trim()) {
                badge.textContent = 'Cookie 已配置';
                badge.className = 'badge badge-success';
                badge.style.color = 'var(--success)';
                badge.style.background = 'rgba(76, 175, 80, 0.1)';
            } else {
                badge.textContent = '未配置 Cookie';
                badge.className = 'badge';
                badge.style.color = 'var(--error)';
                badge.style.background = 'rgba(229, 62, 62, 0.1)';
            }
        }
    },

    async saveCookie() {
        const textarea = document.getElementById('yb-cookie-textarea');
        const cookieVal = textarea ? textarea.value.trim() : '';

        try {
            const settings = await API.settings.get();
            settings.yuanbao_cookie = cookieVal;
            await API.settings.save(settings);
            Toast.success('腾讯元宝 Cookie 保存成功！');
            this.settings = settings;
            this.updateUI(settings);
        } catch (err) {
            Toast.error('保存失败: ' + err.message);
        }
    },

    async clearCookie() {
        Modal.confirm('清除 Cookie 凭证', '确定要清除已保存的腾讯元宝 Cookie 凭证吗？清除后将无法在本地运行解析，解析请求将转发到云端公共中继节点。', async () => {
            try {
                const settings = await API.settings.get();
                settings.yuanbao_cookie = '';
                await API.settings.save(settings);
                Toast.success('元宝凭证已清空');
                this.settings = settings;
                this.updateUI(settings);
            } catch (err) {
                Toast.error('操作失败');
            }
        });
    },

    async startCookieAcquisition() {
        const btn = document.getElementById('btn-yb-capture-cookie');
        const badge = document.getElementById('yb-login-status-badge');

        if (!btn) return;

        btn.disabled = true;
        btn.innerHTML = '<span class="spinner" style="width: 14px; height: 14px; border-width: 2px; display: inline-block; vertical-align: middle; margin-right: 6px;"></span> 启动浏览器中...';

        try {
            const data = await API.channels.startCookieAcquisition();
            Toast.success(data.message);

            if (badge) {
                badge.textContent = '等待扫码登录...';
                badge.style.color = '#3182ce';
                badge.style.background = 'rgba(49, 130, 206, 0.1)';
            }

            if (this.cookiePollTimer) clearInterval(this.cookiePollTimer);

            this.cookiePollTimer = setInterval(async () => {
                try {
                    const status = await API.channels.cookieAcquisitionStatus();

                    if (status.status === 'running') {
                        btn.innerHTML = '<span class="spinner" style="width: 14px; height: 14px; border-width: 2px; display: inline-block; vertical-align: middle; margin-right: 6px;"></span> 等待微信登录中...';
                    } else if (status.status === 'success') {
                        clearInterval(this.cookiePollTimer);
                        this.cookiePollTimer = null;

                        btn.disabled = false;
                        btn.innerHTML = '🚀 自动扫码登录获取';

                        Toast.success('微信扫码登录腾讯元宝成功，Cookie 已自动获取并保存！');
                        await this.loadSettings();
                    } else if (status.status === 'failed') {
                        clearInterval(this.cookiePollTimer);
                        this.cookiePollTimer = null;

                        btn.disabled = false;
                        btn.innerHTML = '🚀 自动扫码登录获取';

                        Toast.error('获取 Cookie 失败: ' + status.error);
                        await this.loadSettings();
                    }
                } catch (err) {
                    clearInterval(this.cookiePollTimer);
                    this.cookiePollTimer = null;
                    btn.disabled = false;
                    btn.innerHTML = '🚀 自动扫码登录获取';
                }
            }, 2000);

        } catch (err) {
            btn.disabled = false;
            btn.innerHTML = '🚀 自动扫码登录获取';
            Toast.error('唤起浏览器失败: ' + err.message);
        }
    },

    async checkProxyStatus() {
        try {
            const status = await API.channels.getProxyStatus();
            this.renderProxyUI(status);
        } catch (err) {
            console.error('Failed to get proxy status:', err);
        }
    },

    renderProxyUI(status) {
        this.lastProxyStatus = status || null;
        const proxyBadge = document.getElementById('proxy-status-badge');
        const certBadge = document.getElementById('cert-status-badge');
        const toggleBtn = document.getElementById('btn-toggle-proxy');
        const installBtn = document.getElementById('btn-install-cert');
        const uninstallBtn = document.getElementById('btn-uninstall-cert');
        const restoreBtn = document.getElementById('btn-restore-liteapp');
        const modeSelect = document.getElementById('proxy-mode-select');
        const manualGuide = document.getElementById('manual-proxy-guide');
        const liteappBanner = document.getElementById('liteapp-config-banner');
        const cfgMode = status.configured_proxy_mode || status.proxy_mode || 'system';
        const activeMode = status.proxy_mode || cfgMode;
        const port = status.proxy_port || 5202;
        if (modeSelect && modeSelect.value !== cfgMode) {
            modeSelect.value = cfgMode;
        }
        if (manualGuide) {
            if (cfgMode === 'manual' || activeMode === 'manual') {
                const addr = `127.0.0.1:${port}`;
                manualGuide.style.display = 'block';
                manualGuide.innerHTML = `
                    <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap;">
                        <div>
                            <strong>🧭 微信内置代理模式（不修改系统代理，不影响 Clash / Surge 等）：</strong>
                            请在微信「设置 → 网络代理设置」中填入地址 <code>127.0.0.1</code>、端口 <code>${port}</code>${status.proxy_running ? '（当前已开始监听）' : '（点击启动同步助手后开始监听）'}。
                        </div>
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsLoginPage.copyProxyAddr('${addr}')">📋 复制 ${addr}</button>
                    </div>
                `;
            } else {
                manualGuide.style.display = 'none';
                manualGuide.innerHTML = '';
            }
        }
        
        if (!proxyBadge || !toggleBtn) return;
        
        if (status.proxy_running) {
            proxyBadge.textContent = '运行中';
            proxyBadge.style.background = '#07c160';
            proxyBadge.style.color = 'white';
            toggleBtn.textContent = '🛑 关闭同步助手';
            toggleBtn.className = 'btn btn-secondary';
            toggleBtn.style.borderColor = 'rgba(255,59,48,0.2)';
            toggleBtn.style.color = '#ff3b30';
        } else {
            proxyBadge.textContent = '已关闭';
            proxyBadge.style.background = 'rgba(0,0,0,0.08)';
            proxyBadge.style.color = 'var(--text-secondary)';
            toggleBtn.textContent = '🚀 启动同步助手';
            toggleBtn.className = 'btn btn-primary';
            toggleBtn.style.color = '';
            toggleBtn.style.borderColor = '';
        }
        
        if (certBadge && installBtn && uninstallBtn) {
            if (status.cert_installed) {
                certBadge.innerHTML = 'CA 证书: <strong style="color: #07c160;">已信任</strong>';
                installBtn.style.display = 'none';
                uninstallBtn.style.display = 'inline-flex';
            } else {
                certBadge.innerHTML = 'CA 证书: <strong style="color: #ff9500;">未信任</strong>';
                installBtn.style.display = 'inline-flex';
                uninstallBtn.style.display = 'none';
            }
        }

        const lc = status.liteapp_config;
        if (restoreBtn) {
            restoreBtn.style.display = (lc && lc.has_backup) ? 'inline-flex' : 'none';
        }
        const diagGrid = document.getElementById('channels-diag-grid');
        if (diagGrid) {
            const esc = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
            const hb = status.heartbeat || {};
            const lcStatus = lc ? lc.status : 'not_found';
            const lcCls = (lcStatus === 'disabled' || lcStatus === 'patched') ? 'ok' : ((lcStatus === 'enabled' || lcStatus === 'deferred' || lcStatus === 'tcc_blocked' || lcStatus === 'unknown') ? 'warn' : 'idle');
            const lcText = (lcStatus === 'disabled' || lcStatus === 'patched')
                ? '已关闭 (handleFinder=false)'
                : (lcStatus === 'enabled' || lcStatus === 'deferred')
                    ? '灰度已开启 (阻断注入)'
                    : (lcStatus === 'unknown')
                        ? '未显式设置 (需核验)'
                        : (lcStatus === 'tcc_blocked' ? '沙盒权限受限' : '未检测到/旧版');
            const hbCls = hb.connected ? (hb.api_ready ? 'ok' : 'warn') : 'idle';
            const hbText = hb.connected
                ? `已连通 (${hb.mode === 'liteapp' ? 'LiteApp' : 'Web'} · ${hb.ready_apis || 0} API)`
                : '未检测到微信页面';
            const upText = status.upstream_proxy ? `链式: ${status.upstream_proxy}` : '直连出网';
            diagGrid.innerHTML = `
                <div class="ch-diag-item"><span class="ch-dot ${status.proxy_running ? 'ok' : 'idle'}"></span><div class="ch-diag-body"><div class="ch-diag-label">本地代理</div><div class="ch-diag-value">${status.proxy_running ? `127.0.0.1:${esc(port)} (${activeMode === 'manual' ? '微信内置' : '系统代理'})` : `未启动 (${cfgMode === 'manual' ? '微信内置' : '系统代理'})`}</div></div></div>
                <div class="ch-diag-item"><span class="ch-dot ${status.cert_installed ? 'ok' : 'warn'}"></span><div class="ch-diag-body"><div class="ch-diag-label">CA 根证书</div><div class="ch-diag-value">${status.cert_installed ? '已受系统信任' : '未信任'}</div></div></div>
                <div class="ch-diag-item"><span class="ch-dot ${status.upstream_proxy ? 'ok' : 'idle'}"></span><div class="ch-diag-body"><div class="ch-diag-label">上游 VPN 探测</div><div class="ch-diag-value" title="${esc(upText)}">${esc(upText)}</div></div></div>
                <div class="ch-diag-item"><span class="ch-dot ${lcCls}"></span><div class="ch-diag-body"><div class="ch-diag-label">LiteApp 灰度</div><div class="ch-diag-value">${esc(lcText)}</div></div></div>
                <div class="ch-diag-item"><span class="ch-dot ${hbCls}"></span><div class="ch-diag-body"><div class="ch-diag-label">微信页面心跳</div><div class="ch-diag-value" title="${esc(hb.nickname || hb.url || '')}">${esc(hbText)}</div></div></div>
            `;
        }
        if (liteappBanner) {
            const esc = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
            if (!lc || lc.status === 'not_found') {
                liteappBanner.style.display = 'none';
                liteappBanner.innerHTML = '';
            } else if (lc.status === 'enabled' || lc.status === 'deferred') {
                const filesHtml = (lc.active_files || []).map(f =>
                    `<div style="font-family:monospace;font-size:0.78rem;word-break:break-all;margin-top:4px;">[${esc(f.version)}] ${esc(f.path)} (handleFinder=${esc(f.handle_finder)})</div>`
                ).join('');
                liteappBanner.style.display = 'block';
                liteappBanner.style.background = 'rgba(255, 149, 0, 0.12)';
                liteappBanner.style.border = '1px solid rgba(255, 149, 0, 0.35)';
                liteappBanner.style.color = 'var(--text-primary)';
                liteappBanner.innerHTML = `<strong>⚠️ 检测到微信 4.2.x 视频号 LiteApp 灰度已开启（handleFinder=true）：</strong>该模式下微信本地渲染视频号，页面不走代理会导致无法注入按钮。请先彻底退出微信，再点击「🔧 关闭 LiteApp 灰度」。${filesHtml}`;
            } else if (lc.status === 'unknown') {
                const filesHtml = (lc.active_files || []).map(f =>
                    `<div style="font-family:monospace;font-size:0.78rem;word-break:break-all;margin-top:4px;">[${esc(f.version)}] ${esc(f.path)} (handleFinder=${esc(f.handle_finder === null || f.handle_finder === undefined ? '未设置' : f.handle_finder)})</div>`
                ).join('');
                liteappBanner.style.display = 'block';
                liteappBanner.style.background = 'rgba(255, 149, 0, 0.12)';
                liteappBanner.style.border = '1px solid rgba(255, 149, 0, 0.35)';
                liteappBanner.style.color = 'var(--text-primary)';
                liteappBanner.innerHTML = `<strong>⚠️ LiteApp 灰度状态待核验：</strong>${esc(lc.message)}${filesHtml}`;
            } else if (lc.status === 'patched' || lc.status === 'disabled') {
                const hb = status.heartbeat || {};
                const verifyHint = !hb.connected
                    ? (lc.wechat_running
                        ? '<div style="margin-top:4px;font-size:0.8rem;color:var(--text-secondary);">提示：检测到微信正在运行但尚未收到新页面心跳。若刚修改过配置，请彻底退出并重开微信（macOS 按 Command+Q），再打开任意视频号页面核验按钮是否出现。</div>'
                        : '<div style="margin-top:4px;font-size:0.8rem;color:var(--text-secondary);">提示：打开微信并进入视频号页面后，上方「微信页面心跳」变为已连通，即表示 Web 注入真实生效。</div>')
                    : '';
                liteappBanner.style.display = 'block';
                liteappBanner.style.background = 'rgba(7, 193, 96, 0.08)';
                liteappBanner.style.border = '1px solid rgba(7, 193, 96, 0.25)';
                liteappBanner.style.color = 'var(--text-primary)';
                liteappBanner.innerHTML = `<strong>✅ LiteApp 灰度自检通过：</strong><code>handleFinder=false</code>（已禁用视频号原生灰度接管${lc.has_backup ? '，原配置已备份' : ''}）。${verifyHint}`;
            } else if (lc.status === 'tcc_blocked') {
                liteappBanner.style.display = 'block';
                liteappBanner.style.background = 'rgba(255, 149, 0, 0.12)';
                liteappBanner.style.border = '1px solid rgba(255, 149, 0, 0.35)';
                liteappBanner.style.color = 'var(--text-primary)';
                liteappBanner.innerHTML = `
                    <div><strong>⚠️ 系统沙盒限制：</strong>${esc(lc.message)}</div>
                    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px;">
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsLoginPage.openRadiumDir()">📂 在访达中打开 radium 目录</button>
                        <button class="btn btn-secondary btn-sm" onclick="ChannelsLoginPage.openPrivacySettings()">⚙️ 打开系统设置（完全磁盘访问权限）</button>
                    </div>
                `;
            } else {
                liteappBanner.style.display = 'none';
                liteappBanner.innerHTML = '';
            }
        }
    },

    async toggleProxy() {
        const toggleBtn = document.getElementById('btn-toggle-proxy');
        if (toggleBtn) toggleBtn.disabled = true;
        
        try {
            const status = await API.channels.getProxyStatus();
            if (status.proxy_running) {
                const stopRes = await API.channels.stopProxy();
                Toast.success((stopRes && stopRes.message) || '同步助手已成功关闭');
            } else {
                Toast.info('正在启动服务，请注意系统弹窗并允许证书安装...');
                const res = await API.channels.startProxy();
                if (res && res.cert_installed === false) {
                    Toast.warning(res.warning || '代理已启动，但 CA 证书尚未受信任，请手动导入证书');
                    this.showManualCertGuide(res.cert_path, res.warning);
                } else {
                    Toast.success((res && res.message) || '同步助手启动成功！');
                }
                const cc = res && res.cache_cleanup;
                const lc = res && res.liteapp_config;
                let guideShown = false;
                if (cc) {
                    if (cc.status === 'deferred' || cc.status === 'tcc_blocked') {
                        Toast.warning(cc.message);
                        if (res.cert_installed !== false) {
                            this.showMissingButtonGuide(cc, lc);
                            guideShown = true;
                        }
                    } else if (cc.status === 'evicted') {
                        Toast.info(cc.message);
                    }
                }
                if (lc) {
                    if (lc.status === 'patched') {
                        Toast.success(lc.message);
                    } else if (lc.status === 'deferred' || lc.status === 'tcc_blocked') {
                        Toast.warning(lc.message);
                        if (!guideShown && res.cert_installed !== false) {
                            this.showMissingButtonGuide(cc, lc);
                        }
                    }
                }
            }
            await this.checkProxyStatus();
        } catch (err) {
            Toast.error('同步助手操作失败: ' + err.message);
        } finally {
            if (toggleBtn) toggleBtn.disabled = false;
        }
    },

    async changeProxyMode(mode) {
        try {
            const res = await API.channels.setProxyMode(mode);
            if (res && res.restart_required) {
                Toast.warning(res.message || '代理模式已保存，请重启同步助手生效');
            } else {
                Toast.success((res && res.message) || '代理模式已更新');
            }
            await this.checkProxyStatus();
        } catch (err) {}
    },

    async copyProxyAddr(addr) {
        try {
            await navigator.clipboard.writeText(addr);
            Toast.success(`已复制代理地址: ${addr}`);
        } catch (_) {
            Toast.warning(`请手动复制: ${addr}`);
        }
    },

    async installCert() {
        const installBtn = document.getElementById('btn-install-cert');
        if (installBtn) installBtn.disabled = true;
        
        try {
            Toast.info('正在生成并安装证书，请在系统弹窗中确认信任...');
            await API.channels.installCert();
            Toast.success('证书安装成功！');
            await this.checkProxyStatus();
        } catch (err) {
            Toast.error('安装证书失败: ' + err.message);
            this.showManualCertGuide(err?.data?.cert_path, err?.message);
        } finally {
            if (installBtn) installBtn.disabled = false;
        }
    },

    showManualCertGuide(certPath = '', reason = '') {
        const esc = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
        const pathBlock = certPath
            ? `<div style="margin:8px 0;padding:8px 10px;background:var(--bg-tertiary,#f5f5f7);border-radius:6px;font-family:monospace;font-size:12px;word-break:break-all;">证书本地路径: ${esc(certPath)}</div>`
            : '';
        Modal.open({
            title: '🛡️ 手动安装 CA 根证书',
            content: `
                <div style="font-size:0.9rem;line-height:1.65;color:var(--text-secondary);">
                    ${reason ? `<p style="color:var(--error,#d93025);margin-bottom:10px;">${esc(reason)}</p>` : ''}
                    ${pathBlock}
                    <p><strong>Windows 安装步骤：</strong></p>
                    <ol style="padding-left:18px;margin:6px 0 12px;">
                        <li>点击下方按钮下载 <code>ca.crt</code>（或直接双击上面的本地路径文件）。</li>
                        <li>选择「安装证书」→「当前用户」→「将所有的证书都放入下列存储」→ 浏览选择「<strong>受信任的根证书颁发机构</strong>」。</li>
                        <li>在系统安全警告弹窗中点击「是」，完成后重新点击刷新状态即可。</li>
                    </ol>
                    <p><strong>macOS 安装步骤：</strong>双击 <code>ca.crt</code> 导入「登录」钥匙串，并在「钥匙串访问」中将其信任设置改为「始终信任」。</p>
                    <div style="margin-top:14px;">
                        <a class="btn btn-primary" href="/api/channels/proxy/download-cert" download="ca.crt">⬇️ 下载 ca.crt 证书手动安装</a>
                    </div>
                </div>
            `
        });
    },

    showMissingButtonGuide(cacheCleanup = null, liteappConfig = null) {
        const esc = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
        const lc = liteappConfig || (this.lastProxyStatus && this.lastProxyStatus.liteapp_config) || null;
        const alertHtml = cacheCleanup && cacheCleanup.message
            ? `<div style="margin-bottom:12px;padding:10px 12px;border-radius:8px;background:rgba(255,149,0,0.12);border:1px solid rgba(255,149,0,0.35);color:var(--text-primary);font-size:0.86rem;line-height:1.55;">
                <strong>⚠️ 缓存检测状态：</strong>${esc(cacheCleanup.message)}
               </div>`
            : '';
        const liteappFilesHtml = (lc && Array.isArray(lc.active_files) && lc.active_files.length)
            ? lc.active_files.map(f =>
                `<div style="font-family:monospace;font-size:0.78rem;word-break:break-all;margin-top:4px;">[${esc(f.version)}] ${esc(f.path)} (handleFinder=${esc(f.handle_finder)})</div>`
              ).join('')
            : '';
        const liteappAlertHtml = lc && lc.message
            ? `<div style="margin-bottom:12px;padding:10px 12px;border-radius:8px;background:rgba(49,130,206,0.1);border:1px solid rgba(49,130,206,0.3);color:var(--text-primary);font-size:0.86rem;line-height:1.55;">
                <strong>🧩 LiteApp 灰度自检：</strong>${esc(lc.message)}${liteappFilesHtml}
               </div>`
            : '';
        Modal.open({
            title: '❓ 新版微信看不到【同步当前作者作品】按钮排查步骤',
            content: `
                <div style="font-size:0.88rem;line-height:1.65;color:var(--text-secondary);">
                    ${alertHtml}
                    ${liteappAlertHtml}
                    <p style="margin:0 0 8px;">新版微信（4.2.x）默认启用 <strong>LiteApp</strong> 渲染，若按钮未出现请按顺序检查：</p>
                    <ol style="padding-left:18px;margin:0 0 12px;">
                        <li style="margin-bottom:6px;"><strong>确认服务与证书就绪：</strong>本页「同步助手」显示 <span style="color:#07c160;font-weight:600;">运行中</span> 且「CA 证书」显示 <span style="color:#07c160;font-weight:600;">已信任</span>。</li>
                        <li style="margin-bottom:6px;">
                            <strong>清除微信旧版 LiteApp 缓存（最常见）：</strong>
                            <ul style="padding-left:16px;margin:4px 0;">
                                <li><strong>macOS：</strong>先按 <code>Command + Q</code> 彻底退出微信 → 打开访达按 <code>Command + Shift + G</code> 前往 <code>~/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data/radium</code> → 移走或删除 <code>cache</code> 与 <code>web/profiles</code>。</li>
                                <li><strong>Windows：</strong>右键系统托盘彻底退出微信（含后台 <code>WeChatAppEx</code> / <code>Weixin</code> 进程）→ 点击本页「🧹 清理缓存」或重启同步助手自动备份清理。</li>
                            </ul>
                        </li>
                        <li style="margin-bottom:6px;"><strong>排查代理冲突：</strong>暂时退出 Clash / Surge / v2ray 等其他代理软件，避免微信流量绕过本地代理（<code>127.0.0.1:5202</code>）。</li>
                        <li style="margin-bottom:6px;"><strong>重新进入作者主页：</strong>重启微信 → 打开视频号 → 点进<strong>任意作者个人主页</strong>，按钮会出现在操作区（<code>批量下载</code> / <code>同步作品</code>），若页面改版则 1 秒内会在<strong>右下角浮出绿色【同步当前作者作品】悬浮条</strong>。</li>
                        <li><strong>关闭 4.2.x LiteApp 灰度（#639）：</strong>彻底退出微信后，可直接点击下方「🔧 一键关闭 LiteApp 灰度」自动备份并修改最新 <code>engineConfig.json</code> 的 <code>featureSwitch.handleFinder</code> 为 <code>false</code>（也可在恢复按钮处随时还原）。</li>
                    </ol>
                    <div style="display:flex;gap:8px;justify-content:flex-end;flex-wrap:wrap;margin-top:12px;">
                        ${(cacheCleanup?.status === 'tcc_blocked' || lc?.status === 'tcc_blocked') ? `
                            <button class="btn btn-secondary" onclick="ChannelsLoginPage.openRadiumDir()">📂 在访达中打开 radium 目录</button>
                            <button class="btn btn-secondary" onclick="ChannelsLoginPage.openPrivacySettings()">⚙️ 打开系统设置</button>
                        ` : ''}
                        <button class="btn btn-secondary" onclick="Modal.close(); ChannelsLoginPage.disableLiteAppConfig();">🔧 一键关闭 LiteApp 灰度</button>
                        <button class="btn btn-secondary" onclick="Modal.close(); ChannelsLoginPage.clearWechatCache();">🧹 尝试一键清理缓存</button>
                        <button class="btn btn-primary" onclick="Modal.close();">我知道了</button>
                    </div>
                </div>
            `
        });
    },

    async uninstallCert() {
        const uninstallBtn = document.getElementById('btn-uninstall-cert');
        if (uninstallBtn) uninstallBtn.disabled = true;

        try {
            await API.channels.uninstallCert();
            Toast.success('证书卸载成功！');
            await this.checkProxyStatus();
        } catch (err) {
            Toast.error('卸载证书失败: ' + err.message);
        } finally {
            if (uninstallBtn) uninstallBtn.disabled = false;
        }
    },

    async disableLiteAppConfig() {
        if (!confirm('此操作将自动备份微信最新的 engineConfig.json，并将 featureSwitch.handleFinder / handleFinderLive 改为 false，以回退至可注入网页模式。\n\n请在点击【确定】前确保已【彻底退出并关闭微信】！是否继续？')) {
            return;
        }
        const btn = document.getElementById('btn-disable-liteapp');
        if (btn) {
            btn.disabled = true;
            btn.innerHTML = '<span class="spinner" style="width: 14px; height: 14px; border-width: 2px; display: inline-block; vertical-align: middle; margin-right: 6px;"></span> 处理中...';
        }
        try {
            const res = await API.channels.disableLiteAppConfig();
            Toast.success(res.message || '已关闭微信 LiteApp 视频号灰度！请重新打开微信生效。');
            await this.checkProxyStatus();
        } catch (err) {
            if (err?.data?.status === 'tcc_blocked' || (err?.message || '').includes('Operation not permitted')) {
                this.showTccBlockedModal('修改 LiteApp 配置', err.message || '');
            }
        } finally {
            if (btn) {
                btn.disabled = false;
                btn.innerHTML = '🔧 关闭 LiteApp 灰度';
            }
        }
    },

    async restoreLiteAppConfig() {
        if (!confirm('确定要恢复微信 engineConfig.json 原始备份吗？\n\n请在点击【确定】前确保已【彻底退出并关闭微信】！')) {
            return;
        }
        const btn = document.getElementById('btn-restore-liteapp');
        if (btn) {
            btn.disabled = true;
            btn.innerHTML = '<span class="spinner" style="width: 14px; height: 14px; border-width: 2px; display: inline-block; vertical-align: middle; margin-right: 6px;"></span> 恢复中...';
        }
        try {
            const res = await API.channels.restoreLiteAppConfig();
            Toast.success(res.message || '已恢复微信 LiteApp 配置！');
            await this.checkProxyStatus();
        } catch (err) {
            if (err?.data?.status === 'tcc_blocked' || (err?.message || '').includes('Operation not permitted')) {
                this.showTccBlockedModal('恢复 LiteApp 配置', err.message || '');
            }
        } finally {
            if (btn) {
                btn.disabled = false;
                btn.innerHTML = '↩️ 恢复 LiteApp 配置';
            }
        }
    },

    async clearWechatCache() {
        if (!confirm('此操作将尝试清除微信内置浏览器的网页缓存，以解决视频号 API 无法初始化或页面打不开的问题。\n\n请在点击【确定】之前，确保您已在电脑上【彻底退出并关闭微信】！是否继续？')) {
            return;
        }

        const btn = document.getElementById('btn-clear-cache');
        if (btn) {
            btn.disabled = true;
            btn.innerHTML = '<span class="spinner" style="width: 14px; height: 14px; border-width: 2px; display: inline-block; vertical-align: middle; margin-right: 6px;"></span> 正在清除...';
        }

        try {
            const res = await API.channels.clearCache();
            alert(res.message || '已成功清除微信网页缓存！');
            Toast.success('清除缓存成功！');
        } catch (err) {
            if (
                err?.data?.status === 'tcc_blocked' ||
                err?.code === 'TCC_BLOCKED' ||
                (err?.message || '').includes('Operation not permitted')
            ) {
                this.showTccBlockedModal('清理微信缓存', err.message || '', err?.data?.radium_dir || '');
            }
        } finally {
            if (btn) {
                btn.disabled = false;
                btn.innerHTML = '🧹 清理缓存';
            }
        }
    },

    async openRadiumDir() {
        try {
            const res = await API.channels.openRadiumDir();
            Toast.success(res.message || '已在访达中打开微信 radium 目录');
        } catch (_) {}
    },

    async openPrivacySettings() {
        try {
            const res = await API.channels.openPrivacySettings();
            Toast.success(res.message || '已打开系统设置 → 完全磁盘访问权限');
        } catch (_) {}
    },

    showTccBlockedModal(actionLabel, detailMessage, radiumPath = '') {
        const esc = (v) => String(v ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
        const displayPath = radiumPath || '~/Library/Containers/com.tencent.xinWeChat/Data/Documents/app_data/radium';
        Modal.open({
            title: '🔒 macOS 系统沙盒限制（TCC）',
            content: `
                <div style="font-size:0.88rem;line-height:1.65;color:var(--text-secondary);">
                    <div style="margin-bottom:12px;padding:10px 12px;border-radius:8px;background:rgba(255,149,0,0.12);border:1px solid rgba(255,149,0,0.35);color:var(--text-primary);">
                        <strong>${esc(actionLabel)}被 macOS 沙盒拦截：</strong><br>${esc(detailMessage)}
                    </div>
                    <p style="margin:0 0 6px;color:var(--text-primary);"><strong>方案一（无需授权，推荐快速处理）：</strong></p>
                    <ol style="padding-left:18px;margin:0 0 10px;">
                        <li>先按 <code>Command + Q</code> <strong>彻底退出微信</strong>。</li>
                        <li>点击下方「<strong>📂 在访达中打开 radium 目录</strong>」，移走或删除 <code>cache</code> 与 <code>web/profiles</code>（若是关闭 LiteApp 灰度，则编辑最新版本的 <code>engineConfig.json</code>，将 <code>featureSwitch.handleFinder</code> 改为 <code>false</code>）。</li>
                    </ol>
                    <div style="margin:6px 0 12px;padding:8px 10px;background:var(--bg-tertiary,rgba(0,0,0,0.05));border-radius:6px;font-family:monospace;font-size:0.78rem;word-break:break-all;">${esc(displayPath)}</div>
                    <p style="margin:0 0 6px;color:var(--text-primary);"><strong>方案二（一次授权，后续支持一键自动处理）：</strong></p>
                    <p style="margin:0 0 14px;">点击下方「<strong>⚙️ 打开系统设置（完全磁盘访问权限）</strong>」，在列表中勾选启动本工具的终端 / IDE / 应用后重启本服务，即可直接一键清理缓存与关闭灰度。</p>
                    <div style="display:flex;gap:8px;justify-content:flex-end;flex-wrap:wrap;">
                        <button class="btn btn-primary" onclick="ChannelsLoginPage.openRadiumDir()">📂 在访达中打开 radium 目录</button>
                        <button class="btn btn-secondary" onclick="ChannelsLoginPage.openPrivacySettings()">⚙️ 打开系统设置（完全磁盘访问权限）</button>
                        <button class="btn btn-secondary" onclick="Modal.close()">我知道了</button>
                    </div>
                </div>
            `
        });
    }
};
