/**
 * 管理面板登录认证（服务端部署形态启用；桌面版本地模式自动跳过）
 *
 * - check()：应用启动时调用 /api/admin/me，未登录则展示全屏登录遮罩
 * - onUnauthorized()：API 层收到 401 + AUTH_REQUIRED 时回调（会话过期 / 被吊销）
 * - renderUserBox()：侧边栏底部展示当前用户与「修改密码 / 退出登录」
 */
const AdminAuth = {
    enabled: false,
    user: null,
    /** 仍在用默认密码时由 /api/admin/me 下发，用于登录页默认填充 */
    defaultLogin: null,
    /** 当前账号是否仍在使用默认密码（登录后据此引导改密） */
    mustChangePassword: false,
    _overlayShown: false,
    _pwdPromptShown: false,
    _startingApp: false,

    esc(s) {
        const div = document.createElement('div');
        div.textContent = s == null ? '' : String(s);
        return div.innerHTML;
    },

    /** 启动检查：返回 true 表示可直接启动应用；false 表示已展示登录遮罩等待登录 */
    async check() {
        try {
            const data = await API.admin.me();
            this.enabled = !!data.auth_enabled;
            this.user = data && data.username ? { username: data.username, role: data.role || 'viewer' } : null;
            this.mustChangePassword = !!data.must_change_password;
            return true;
        } catch (err) {
            if (err && (err.code === 'AUTH_REQUIRED' || err.status === 401)) {
                this.enabled = true;
                this.user = null;
                this.mustChangePassword = false;
                this.defaultLogin = (err.data && err.data.default_login) || null;
                // 首次进入登录页不展示红色提示条，仅会话过期/吊销时才提示
                this.showLogin();
                return false;
            }
            // 其它异常（网络/服务未就绪）：仍展示登录页并提示，避免白屏
            this.enabled = true;
            this.user = null;
            this.mustChangePassword = false;
            this.defaultLogin = null;
            this.showLogin((err && err.message) || '无法连接服务');
            return false;
        }
    },

    /** API 返回 401 AUTH_REQUIRED 时由 api.js 调用 */
    onUnauthorized(message) {
        this.user = null;
        this.mustChangePassword = false;
        this.showLogin(message || '登录已过期，请重新登录');
    },

    _ensureRoot() {
        let root = document.getElementById('admin-login-root');
        if (!root) {
            root = document.createElement('div');
            root.id = 'admin-login-root';
            document.body.appendChild(root);
        }
        return root;
    },

    showLogin(message) {
        const root = this._ensureRoot();
        if (this._overlayShown) {
            const msgEl = document.getElementById('admin-login-msg');
            if (msgEl && message) {
                msgEl.textContent = message;
                msgEl.style.display = 'block';
            }
            return;
        }
        this._overlayShown = true;
        const prefill = this.defaultLogin || {};
        const prefillUser = this.esc(prefill.username || '');
        const prefillPass = this.esc(prefill.password || '');
        const hasPrefill = !!(prefill.username && prefill.password);

        root.innerHTML = `
            <div class="admin-login-mask">
                <div class="admin-login-card" role="dialog" aria-modal="true" aria-labelledby="admin-login-title">
                    <div class="admin-login-brand">
                        <div class="admin-login-logo" aria-hidden="true">
                            <svg viewBox="0 0 24 24" fill="none" xmlns="http://www.w3.org/2000/svg">
                                <path d="M12 2L2 7L12 12L22 7L12 2Z" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
                                <path d="M2 17L12 22L22 17" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
                                <path d="M2 12L12 17L22 12" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/>
                            </svg>
                        </div>
                        <h1 class="admin-login-title" id="admin-login-title">Media Tools</h1>
                        <p class="admin-login-subtitle">管理后台登录</p>
                    </div>
                    <form id="admin-login-form" autocomplete="on" novalidate>
                        <div class="form-group">
                            <label class="form-label" for="admin-login-username">用户名</label>
                            <input class="form-input admin-login-input" id="admin-login-username" name="username"
                                   autocomplete="username" placeholder="请输入用户名" spellcheck="false" autocapitalize="off"
                                   value="${prefillUser}" />
                        </div>
                        <div class="form-group">
                            <label class="form-label" for="admin-login-password">密码</label>
                            <div class="admin-login-password">
                                <input class="form-input admin-login-input" id="admin-login-password" name="password"
                                       type="password" autocomplete="current-password" placeholder="请输入密码"
                                       value="${prefillPass}" />
                                <button type="button" class="admin-login-eye" id="admin-login-eye"
                                        aria-label="显示密码" aria-pressed="false" title="显示密码"
                                        onclick="AdminAuth.togglePassword()">
                                    <svg class="icon-eye" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                                        <path d="M1 12s4-7 11-7 11 7 11 7-4 7-11 7S1 12 1 12z"/>
                                        <circle cx="12" cy="12" r="3"/>
                                    </svg>
                                    <svg class="icon-eye-off" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                                        <path d="M17.94 17.94A10.94 10.94 0 0 1 12 19c-7 0-11-7-11-7a20.3 20.3 0 0 1 5.06-5.94"/>
                                        <path d="M9.9 4.24A10.94 10.94 0 0 1 12 4c7 0 11 7 11 7a20.3 20.3 0 0 1-3.16 4.19"/>
                                        <path d="M14.12 14.12a3 3 0 1 1-4.24-4.24"/>
                                        <line x1="1" y1="1" x2="23" y2="23"/>
                                    </svg>
                                </button>
                            </div>
                        </div>
                        <div id="admin-login-msg" class="admin-login-msg" role="alert" style="display: none;"></div>
                        <button type="submit" class="btn btn-primary admin-login-submit" id="admin-login-submit">
                            <span id="admin-login-submit-text">登录</span>
                        </button>
                    </form>
                </div>
            </div>
        `;
        const form = document.getElementById('admin-login-form');
        form.addEventListener('submit', (e) => this._submitLogin(e));
        if (message) {
            const msgEl = document.getElementById('admin-login-msg');
            msgEl.textContent = message;
            msgEl.style.display = 'block';
        }
        const userInput = document.getElementById('admin-login-username');
        if (userInput && !hasPrefill) setTimeout(() => userInput.focus(), 50);
    },

    hideLogin() {
        const root = document.getElementById('admin-login-root');
        if (root) root.innerHTML = '';
        this._overlayShown = false;
    },

    togglePassword() {
        const input = document.getElementById('admin-login-password');
        const btn = document.getElementById('admin-login-eye');
        if (!input || !btn) return;
        const show = input.type === 'password';
        input.type = show ? 'text' : 'password';
        btn.setAttribute('aria-pressed', show ? 'true' : 'false');
        btn.setAttribute('aria-label', show ? '隐藏密码' : '显示密码');
        btn.title = show ? '隐藏密码' : '显示密码';
        input.focus();
    },

    async _submitLogin(event) {
        event.preventDefault();
        const form = event.currentTarget;
        // 以表单 DOM 的实际值为准，兼容浏览器自动填充 / 密码管理器（不依赖 input 事件）
        const domUser = (form.elements.namedItem('username') || {}).value || '';
        const domPass = (form.elements.namedItem('password') || {}).value || '';
        const username = domUser.trim();
        const password = domPass;
        const msgEl = document.getElementById('admin-login-msg');
        const btn = document.getElementById('admin-login-submit');
        const btnText = document.getElementById('admin-login-submit-text');

        const showMsg = (text) => {
            msgEl.textContent = text;
            msgEl.style.display = 'block';
        };

        if (!username || !password) {
            showMsg('请输入用户名和密码');
            return;
        }
        if (btn && btn.disabled) return;
        if (btn) btn.disabled = true;
        if (btnText) btnText.textContent = '登录中…';
        if (msgEl) msgEl.style.display = 'none';

        try {
            const data = await API.admin.login(username, password);
            this.enabled = true;
            this.user = { username: data.username || username, role: data.role || 'viewer' };
            this.mustChangePassword = !!data.must_change_password;
            // 仍在用默认密码时记住本次输入的凭据，供改密弹窗预填「原密码」
            this.defaultLogin = this.mustChangePassword ? { username: this.user.username, password } : null;
            this._pwdPromptShown = false;
            this.hideLogin();
            if (typeof App !== 'undefined' && typeof App.startApp === 'function') {
                App.startApp();
            } else {
                window.location.reload();
            }
        } catch (err) {
            if (btnText) btnText.textContent = '登录';
            showMsg((err && err.message) || '登录失败，请稍后重试');
        } finally {
            if (btn) btn.disabled = false;
            if (btnText) btnText.textContent = '登录';
        }
    },

    /** 侧边栏底部当前用户块（仅服务端登录模式显示） */
    renderUserBox() {
        const box = document.getElementById('admin-user-box');
        if (!box) return;
        if (!this.enabled || !this.user) {
            box.style.display = 'none';
            box.innerHTML = '';
            return;
        }
        const isAdmin = this.user.role === 'admin';
        box.style.display = 'block';
        box.innerHTML = `
            <div class="admin-user-line">
                <span class="admin-user-name" title="${this.esc(this.user.username)}">
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                        <path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/>
                        <circle cx="12" cy="7" r="4"/>
                    </svg>
                    <span class="admin-user-name-text">${this.esc(this.user.username)}</span>
                </span>
                <span class="admin-role-badge ${isAdmin ? 'is-admin' : 'is-viewer'}">${isAdmin ? '管理员' : '只读'}</span>
            </div>
            ${this.mustChangePassword ? `
            <button class="admin-pwd-warn" type="button" onclick="AdminAuth.openDefaultPasswordGuide()" title="点击立即修改默认密码">
                <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                    <path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/>
                    <line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/>
                </svg>
                <span>正在使用默认密码，点击修改</span>
            </button>` : ''}
            <div class="admin-user-actions">
                <button class="admin-user-btn" onclick="AdminAuth.openChangePassword()">修改密码</button>
                <button class="admin-user-btn admin-user-btn-danger" onclick="AdminAuth.logout()">退出登录</button>
            </div>
        `;
    },

    async logout() {
        try {
            await API.admin.logout();
        } catch (e) { /* 忽略退出异常 */ }
        this.user = null;
        window.location.reload();
    },

    _defaultOldPassword() {
        if (this.mustChangePassword && this.defaultLogin && this.defaultLogin.username === (this.user && this.user.username)) {
            return this.defaultLogin.password || '';
        }
        return '';
    },

    openChangePassword() {
        const oldVal = this._defaultOldPassword();
        Modal.open({
            title: '修改密码',
            content: `
                <div class="form-group">
                    <label class="form-label" for="admin-old-pwd">原密码</label>
                    <input class="form-input" type="password" id="admin-old-pwd" autocomplete="current-password" value="${this.esc(oldVal)}" />
                </div>
                <div class="form-group">
                    <label class="form-label" for="admin-new-pwd">新密码（至少 8 位）</label>
                    <input class="form-input" type="password" id="admin-new-pwd" autocomplete="new-password" />
                </div>
                <div class="form-group">
                    <label class="form-label" for="admin-new-pwd2">确认新密码</label>
                    <input class="form-input" type="password" id="admin-new-pwd2" autocomplete="new-password" />
                </div>
                <div id="admin-pwd-msg" class="admin-login-msg" style="display:none;"></div>
                <p class="admin-pwd-guide-tip">修改成功后当前登录会话将立即失效，需要重新登录。</p>
            `,
            footer: `
                <button class="btn btn-secondary" onclick="Modal.close()">取消</button>
                <button class="btn btn-primary" id="admin-pwd-submit" onclick="AdminAuth.submitChangePassword()">确认修改</button>
            `,
        });
        const newInput = document.getElementById('admin-new-pwd');
        if (newInput) setTimeout(() => newInput.focus(), 100);
    },

    /** 登录后引导：当前仍在用默认密码 → 自动弹窗提示修改 */
    maybePromptDefaultPassword() {
        if (!this.enabled || !this.mustChangePassword || this._pwdPromptShown) return;
        this._pwdPromptShown = true;
        this.openDefaultPasswordGuide();
    },

    openDefaultPasswordGuide() {
        const oldVal = this._defaultOldPassword();
        Modal.open({
            title: '修改默认密码',
            content: `
                <div class="admin-pwd-guide">
                    <div class="admin-pwd-guide-icon" aria-hidden="true">
                        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">
                            <path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/>
                            <line x1="12" y1="9" x2="12" y2="13"/>
                            <line x1="12" y1="17" x2="12.01" y2="17"/>
                        </svg>
                    </div>
                    <div>
                        <p class="admin-pwd-guide-title">当前账号仍在使用默认密码</p>
                        <p class="admin-pwd-guide-desc">默认密码公开可见，为避免管理后台被未授权访问，请立即设置新的登录密码（至少 8 位）。</p>
                    </div>
                </div>
                <div class="form-group">
                    <label class="form-label" for="admin-guide-old-pwd">原密码</label>
                    <input class="form-input" type="password" id="admin-guide-old-pwd" autocomplete="current-password" value="${this.esc(oldVal)}" />
                </div>
                <div class="form-group">
                    <label class="form-label" for="admin-guide-new-pwd">新密码（至少 8 位）</label>
                    <input class="form-input" type="password" id="admin-guide-new-pwd" autocomplete="new-password" placeholder="请输入新密码" />
                </div>
                <div class="form-group">
                    <label class="form-label" for="admin-guide-new-pwd2">确认新密码</label>
                    <input class="form-input" type="password" id="admin-guide-new-pwd2" autocomplete="new-password" placeholder="请再次输入新密码" />
                </div>
                <div id="admin-guide-msg" class="admin-login-msg" style="display:none;"></div>
                <p class="admin-pwd-guide-tip">修改成功后需要重新登录；也可点击「稍后再说」，之后在侧边栏「修改密码」中更改。</p>
            `,
            footer: `
                <button class="btn btn-secondary" onclick="AdminAuth.dismissPasswordGuide()">稍后再说</button>
                <button class="btn btn-primary" id="admin-guide-submit" onclick="AdminAuth.submitPasswordGuide()">立即修改</button>
            `,
        });
        const newInput = document.getElementById('admin-guide-new-pwd');
        if (newInput) setTimeout(() => newInput.focus(), 120);
    },

    dismissPasswordGuide() {
        Modal.close(true);
        Toast.info('可稍后在侧边栏「修改密码」中更改默认密码');
    },

    submitChangePassword() {
        return this._applyPasswordChange('admin-old-pwd', 'admin-new-pwd', 'admin-new-pwd2', 'admin-pwd-msg', 'admin-pwd-submit');
    },

    submitPasswordGuide() {
        return this._applyPasswordChange('admin-guide-old-pwd', 'admin-guide-new-pwd', 'admin-guide-new-pwd2', 'admin-guide-msg', 'admin-guide-submit');
    },

    async _applyPasswordChange(oldId, newId, newId2, msgId, btnId) {
        const oldPwd = (document.getElementById(oldId) || {}).value || '';
        const newPwd = (document.getElementById(newId) || {}).value || '';
        const newPwd2 = (document.getElementById(newId2) || {}).value || '';
        const msgEl = document.getElementById(msgId);
        const showMsg = (text) => {
            if (!msgEl) return;
            msgEl.textContent = text;
            msgEl.style.display = 'block';
        };
        if (!oldPwd || !newPwd) return showMsg('请填写完整');
        if (newPwd.length < 8) return showMsg('新密码至少 8 位');
        if (newPwd === oldPwd) return showMsg('新密码不能与原密码相同');
        if (newPwd !== newPwd2) return showMsg('两次输入的新密码不一致');

        const btn = document.getElementById(btnId);
        if (btn && btn.disabled) return;
        if (btn) btn.disabled = true;
        try {
            await API.admin.changePassword(oldPwd, newPwd);
            this.mustChangePassword = false;
            this.defaultLogin = null;
            Modal.close(true);
            Toast.success('密码已修改，请使用新密码重新登录');
            setTimeout(() => window.location.reload(), 900);
        } catch (err) {
            showMsg((err && err.message) || '修改失败');
        } finally {
            if (btn) btn.disabled = false;
        }
    },
};
