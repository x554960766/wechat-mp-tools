/**
 * 管理用户组件（仅服务端登录模式 + 当前用户为 admin 时在设置页显示）
 * 列表 / 新增 / 改角色 / 重置密码 / 删除
 */
const AdminUsers = {
    users: [],

    visible() {
        return typeof AdminAuth !== 'undefined' && AdminAuth.enabled
            && AdminAuth.user && AdminAuth.user.role === 'admin';
    },

    esc(s) {
        const div = document.createElement('div');
        div.textContent = s == null ? '' : String(s);
        return div.innerHTML;
    },

    attr(s) {
        return this.esc(s).replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    },

    renderCard() {
        if (!this.visible()) return '';
        return `
            <div class="card" style="margin-top: var(--spacing-lg);">
                <div class="card-header">
                    <h3 class="card-title">👥 管理用户</h3>
                </div>
                <div class="card-body" style="padding: 0 var(--spacing-md) var(--spacing-md);">
                    <div class="form-hint" style="margin: var(--spacing-md) 0 12px;">
                        <strong>管理员</strong>拥有全部权限；<strong>只读</strong>仅可查看账号/文章/下载历史等只读页面。
                        修改密码或角色后，该用户已登录的会话会立即失效。
                    </div>
                    <div id="admin-users-table-wrap">加载中...</div>
                    <div class="form-group" style="margin-top: 16px;">
                        <label class="form-label">新增用户</label>
                        <div style="display: grid; grid-template-columns: 1fr 1fr 120px auto; gap: 8px; align-items: center;">
                            <input class="form-input" id="admin-new-username" placeholder="用户名（字母/数字/._@-）" autocomplete="off" />
                            <input class="form-input" id="admin-new-password" type="password" placeholder="初始密码（至少 8 位）" autocomplete="new-password" />
                            <select class="form-input" id="admin-new-role">
                                <option value="viewer">只读</option>
                                <option value="admin">管理员</option>
                            </select>
                            <button class="btn btn-primary" id="admin-add-user-btn" onclick="AdminUsers.addUser()">添加</button>
                        </div>
                    </div>
                </div>
            </div>
        `;
    },

    async init() {
        const wrap = document.getElementById('admin-users-table-wrap');
        if (!wrap) return;
        await this.load();
    },

    async load() {
        const wrap = document.getElementById('admin-users-table-wrap');
        if (!wrap) return;
        try {
            const data = await API.admin.listUsers();
            this.users = (data && data.users) || [];
            this.renderTable();
        } catch (err) {
            wrap.innerHTML = `<div class="form-hint" style="color: var(--error);">加载用户列表失败：${this.esc((err && err.message) || '未知错误')}</div>`;
        }
    },

    renderTable() {
        const wrap = document.getElementById('admin-users-table-wrap');
        if (!wrap) return;
        const current = (AdminAuth.user && AdminAuth.user.username) || '';
        if (!this.users.length) {
            wrap.innerHTML = '<div class="form-hint">暂无用户</div>';
            return;
        }
        const rows = this.users.map((u) => {
            const isSelf = u.username === current;
            const isAdmin = u.role === 'admin';
            return `
                <tr>
                    <td>
                        <strong>${this.esc(u.username)}</strong>
                        ${isSelf ? '<span class="admin-role-badge is-admin" style="margin-left:6px;">当前</span>' : ''}
                    </td>
                    <td>
                        <select class="form-input" style="padding:4px 8px; font-size:0.82rem; width:auto;"
                                data-username="${this.attr(u.username)}"
                                onchange="AdminUsers.changeRole(this.dataset.username, this.value)">
                            <option value="viewer" ${!isAdmin ? 'selected' : ''}>只读</option>
                            <option value="admin" ${isAdmin ? 'selected' : ''}>管理员</option>
                        </select>
                    </td>
                    <td>
                        <div class="admin-users-actions">
                            <button class="btn btn-secondary" data-username="${this.attr(u.username)}"
                                    onclick="AdminUsers.resetPassword(this.dataset.username)">重置密码</button>
                            ${isSelf ? '' : `<button class="btn btn-secondary" data-username="${this.attr(u.username)}"
                                    onclick="AdminUsers.deleteUser(this.dataset.username)">删除</button>`}
                        </div>
                    </td>
                </tr>
            `;
        }).join('');
        wrap.innerHTML = `
            <table class="admin-users-table">
                <thead>
                    <tr><th>用户名</th><th>角色</th><th style="width:180px;">操作</th></tr>
                </thead>
                <tbody>${rows}</tbody>
            </table>
        `;
    },

    async addUser() {
        const nameEl = document.getElementById('admin-new-username');
        const pwdEl = document.getElementById('admin-new-password');
        const roleEl = document.getElementById('admin-new-role');
        const btn = document.getElementById('admin-add-user-btn');
        const username = (nameEl ? nameEl.value : '').trim();
        const password = pwdEl ? pwdEl.value : '';
        const role = roleEl ? roleEl.value : 'viewer';

        if (!username) return Toast.warning('请输入用户名');
        if (!/^[A-Za-z0-9._@-]{1,32}$/.test(username) || username === '.' || username === '..') {
            return Toast.warning('用户名仅支持 1-32 位字母、数字、._@-');
        }
        if (password.length < 8 || !password.trim()) {
            return Toast.warning('密码至少 8 位且不能全为空白');
        }

        if (btn) btn.disabled = true;
        try {
            await API.admin.addUser(username, password, role);
            Toast.success(`已添加用户 ${username}`);
            if (nameEl) nameEl.value = '';
            if (pwdEl) pwdEl.value = '';
            if (roleEl) roleEl.value = 'viewer';
            await this.load();
        } catch (err) {
            // API 层已弹错误提示
        } finally {
            if (btn) btn.disabled = false;
        }
    },

    changeRole(username, role) {
        const roleLabel = role === 'admin' ? '管理员' : '只读';
        Modal.open({
            title: '修改用户角色',
            content: `<p style="color: var(--text-secondary);">确定将用户「${this.esc(username)}」的角色修改为「${roleLabel}」吗？<br><span style="color:var(--text-muted);font-size:0.82rem;">该用户已登录的会话将立即失效。</span></p>`,
            footer: `
                <button class="btn btn-secondary" onclick="Modal.close()">取消</button>
                <button class="btn btn-primary" data-username="${this.attr(username)}" data-role="${this.attr(role)}"
                        onclick="AdminUsers._confirmChangeRole(this.dataset.username, this.dataset.role)">确定</button>
            `,
            onClose: () => this.renderTable(),
        });
    },

    async _confirmChangeRole(username, role) {
        Modal.close(true);
        try {
            await API.admin.updateUser(username, { role });
            Toast.success('角色已更新');
            if (AdminAuth.user && username === AdminAuth.user.username) {
                Toast.info('当前账号角色已变更，请重新登录');
                setTimeout(() => window.location.reload(), 900);
            } else {
                await this.load();
            }
        } catch (err) {
            await this.load();
        }
    },

    resetPassword(username) {
        Modal.open({
            title: `重置密码 - ${this.esc(username)}`,
            content: `
                <div class="form-group">
                    <label class="form-label" for="admin-reset-pwd">新密码（至少 8 位）</label>
                    <input class="form-input" type="password" id="admin-reset-pwd" autocomplete="new-password" />
                </div>
                <div class="form-hint">重置后该用户的全部已登录会话将立即失效。</div>
                <div id="admin-reset-msg" class="admin-login-msg" style="display:none; margin-top:10px;"></div>
            `,
            footer: `
                <button class="btn btn-secondary" onclick="Modal.close()">取消</button>
                <button class="btn btn-primary" id="admin-reset-submit"
                        data-username="${this.attr(username)}"
                        onclick="AdminUsers.submitResetPassword(this.dataset.username)">确认重置</button>
            `,
        });
    },

    async submitResetPassword(username) {
        const pwdEl = document.getElementById('admin-reset-pwd');
        const msgEl = document.getElementById('admin-reset-msg');
        const btn = document.getElementById('admin-reset-submit');
        const password = pwdEl ? pwdEl.value : '';
        const showMsg = (text) => {
            if (!msgEl) return;
            msgEl.textContent = text;
            msgEl.style.display = 'block';
        };
        if (password.length < 8 || !password.trim()) {
            return showMsg('密码至少 8 位且不能全为空白');
        }
        if (btn) btn.disabled = true;
        try {
            await API.admin.updateUser(username, { password }, { showError: false });
            Modal.close(true);
            Toast.success(`已重置 ${username} 的密码`);
            if (AdminAuth.user && username === AdminAuth.user.username) {
                setTimeout(() => window.location.reload(), 900);
            }
        } catch (err) {
            showMsg((err && err.message) || '重置失败');
        } finally {
            if (btn) btn.disabled = false;
        }
    },

    deleteUser(username) {
        Modal.confirm('删除用户', `确定删除用户「${this.esc(username)}」吗？其已登录的会话将立即失效。`, async () => {
            try {
                await API.admin.deleteUser(username);
                Toast.success(`已删除用户 ${username}`);
                await this.load();
            } catch (err) {
                // API 层已提示
            }
        });
    },
};
