/**
 * 模态框组件
 */
const Modal = {
    overlay: null,
    dialog: null,
    _closeTimer: null,

    init() {
        this.overlay = document.getElementById('modal-overlay');
        this.dialog = document.getElementById('modal-dialog');

        this.overlay.addEventListener('click', (e) => {
            if (e.target === this.overlay) {
                if (this.preventClose) return;
                this.close();
            }
        });

        document.addEventListener('keydown', (e) => {
            if (e.key === 'Escape' && this.overlay.classList.contains('active')) {
                if (this.preventClose) return;
                this.close();
            }
        });
    },

    open(options = {}) {
        if (!this.overlay) this.init();
        if (this._closeTimer) {
            clearTimeout(this._closeTimer);
            this._closeTimer = null;
        }
        this.overlay.classList.remove('closing');

        const { title = '', content = '', footer = '', onClose = null, preventClose = false, theme = '' } = options;
        this.preventClose = preventClose;

        // Clean up theme classes
        this.dialog.classList.remove('theme-white');
        if (theme === 'white' || document.body.classList.contains('dy-theme')) {
            this.dialog.classList.add('theme-white');
        }

        this.dialog.innerHTML = `
            <div class="modal-header">
                <h3 class="modal-title">${title}</h3>
                ${preventClose ? '' : '<button class="modal-close" onclick="Modal.close()">&times;</button>'}
            </div>
            <div class="modal-body">${content}</div>
            ${footer ? `<div class="modal-footer">${footer}</div>` : ''}
        `;

        this._onClose = onClose;
        if (!this.overlay.classList.contains('active')) {
            this.overlay.classList.add('active');
        }
        if (options.onOpen) {
            options.onOpen();
        }
    },

    close(isConfirmed = false) {
        if (!this.overlay) return;
        const onClose = this._onClose;
        this._onClose = null;
        if (!isConfirmed && onClose) onClose();
        if (!this.overlay.classList.contains('active')) return;
        if (this._closeTimer) {
            clearTimeout(this._closeTimer);
            this._closeTimer = null;
        }
        this.overlay.classList.add('closing');
        this._closeTimer = setTimeout(() => {
            this.overlay.classList.remove('active', 'closing');
            this.dialog.classList.remove('theme-white');
            this._closeTimer = null;
        }, 180);
    },

    confirm(title, message, onConfirm, options = {}) {
        this._onConfirm = onConfirm;
        const isWhite = options.theme === 'white' || document.body.classList.contains('dy-theme');
        this.open({
            title,
            content: `<p style="color: ${isWhite ? '#475569' : 'var(--text-secondary)'}">${message}</p>`,
            footer: `
                <button class="btn btn-secondary" onclick="Modal.close()">取消</button>
                <button class="btn btn-primary" onclick="Modal.handleConfirm()">确定</button>
            `,
            theme: isWhite ? 'white' : (options.theme || ''),
        });
    },

    prompt(title, message, defaultValue = '', onConfirm, options = {}) {
        this._onConfirm = onConfirm;
        const isWhite = options.theme === 'white' || document.body.classList.contains('dy-theme');
        const inputId = 'modal-prompt-input-' + Date.now();
        this.open({
            title,
            content: `
                <p style="color: ${isWhite ? '#475569' : 'var(--text-secondary)'}; margin-bottom: 12px;">${message}</p>
                <input type="text" id="${inputId}" class="form-input" style="width: 100%; box-sizing: border-box;" value="${(defaultValue || '').replace(/"/g, '&quot;')}" placeholder="${options.placeholder || '请输入...'}" />
            `,
            footer: `
                <button class="btn btn-secondary" onclick="Modal.close()">取消</button>
                <button class="btn btn-primary" onclick="Modal._handlePromptConfirm('${inputId}')">确定</button>
            `,
            theme: isWhite ? 'white' : (options.theme || ''),
            onOpen: () => {
                setTimeout(() => {
                    const input = document.getElementById(inputId);
                    if (input) {
                        input.focus();
                        input.select();
                        input.addEventListener('keydown', (e) => {
                            if (e.key === 'Enter') {
                                Modal._handlePromptConfirm(inputId);
                            }
                        });
                    }
                }, 100);
            }
        });
    },

    _handlePromptConfirm(inputId) {
        const input = document.getElementById(inputId);
        const val = input ? input.value : '';
        this.close();
        const onConfirm = this._onConfirm;
        this._onConfirm = null;
        if (onConfirm) {
            onConfirm(val);
        }
    },

    handleConfirm() {
        this.close();
        const onConfirm = this._onConfirm;
        this._onConfirm = null;
        if (onConfirm) {
            onConfirm();
        }
    },
};

