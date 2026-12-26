/**
 * 系统设置页面组件
 */
const SettingsPage = {
    settings: {},
    cookiePollTimer: null,
    rssIntervalSchedules: [],

    render() {
        let startOptions = '';
        for (let i = 0; i <= 23; i++) {
            startOptions += `<option value="${i}">${i} 点</option>`;
        }
        let endOptions = '';
        for (let i = 0; i <= 24; i++) {
            endOptions += `<option value="${i}">${i} 点</option>`;
        }
        let minuteOptions = '';
        for (let i = 0; i <= 59; i++) {
            const label = String(i).padStart(2, '0');
            minuteOptions += `<option value="${i}">${label} 分</option>`;
        }

        return `
            <div class="page-header">
                <h2 class="page-title">系统设置</h2>
                <p class="page-description">配置文章抓取、并发下载选项及文件存储目录</p>
            </div>

            <div class="grid grid-2" style="gap: var(--spacing-lg);">
                <!-- 下载配置 -->
                <div class="card">
                    <div class="card-header">
                        <h3 class="card-title">📥 下载与存储配置</h3>
                    </div>
                    <div class="card-body" style="padding: 0 var(--spacing-md) var(--spacing-md);">
                        <div class="form-group">
                            <label class="form-label" for="setting-download-dir">存储目录</label>
                            <input type="text" class="form-input" id="setting-download-dir" placeholder="请输入绝对路径..." />
                            <div class="form-hint">下载的文章、图片和视频将保存在该目录下</div>
                        </div>

                        <div class="form-group">
                            <label class="form-label" for="setting-concurrent">并发下载数 (图片/媒体)</label>
                            <input type="number" class="form-input" id="setting-concurrent" min="1" max="10" />
                            <div class="form-hint">并发下载静态资源的线程数，建议设为 1-3，过高可能被微信限制</div>
                        </div>

                        <div class="form-group" style="margin-top: var(--spacing-md);">
                            <label class="form-label">公众号文章下载类型</label>
                            <div style="display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px 16px;">
                                <label class="form-checkbox-label" style="display: flex; align-items: center; gap: 8px; cursor: pointer; user-select: none;">
                                    <input type="checkbox" id="setting-save-html" style="width: 18px; height: 18px; accent-color: var(--primary);" />
                                    <span>离线 HTML (.html)</span>
                                </label>
                                <label class="form-checkbox-label" style="display: flex; align-items: center; gap: 8px; cursor: pointer; user-select: none;">
                                    <input type="checkbox" id="setting-save-images" style="width: 18px; height: 18px; accent-color: var(--primary);" />
                                    <span>文章图片 (media/)</span>
                                </label>
                                <label class="form-checkbox-label" style="display: flex; align-items: center; gap: 8px; cursor: pointer; user-select: none;">
                                    <input type="checkbox" id="setting-save-markdown" style="width: 18px; height: 18px; accent-color: var(--primary);" />
                                    <span>Markdown (.md)</span>
                                </label>
                                <label class="form-checkbox-label" style="display: flex; align-items: center; gap: 8px; cursor: pointer; user-select: none;">
                                    <input type="checkbox" id="setting-save-data-json" style="width: 18px; height: 18px; accent-color: var(--primary);" />
                                    <span>结构化数据 (data.json)</span>
                                </label>
                                <label class="form-checkbox-label" style="display: flex; align-items: center; gap: 8px; cursor: pointer; user-select: none;">
                                    <input type="checkbox" id="setting-save-pdf" style="width: 18px; height: 18px; accent-color: var(--primary);" />
                                    <span>PDF 文档 (.pdf)</span>
                                </label>
                                <label class="form-checkbox-label" style="display: flex; align-items: center; gap: 8px; cursor: pointer; user-select: none;">
                                    <input type="checkbox" id="setting-save-videos" style="width: 18px; height: 18px; accent-color: var(--primary);" />
                                    <span>文章视频 (media/)</span>
                                </label>
                                <label class="form-checkbox-label" style="display: flex; align-items: center; gap: 8px; cursor: pointer; user-select: none;">
                                    <input type="checkbox" id="setting-save-text" style="width: 18px; height: 18px; accent-color: var(--primary);" />
                                    <span>纯文本 (content.txt)</span>
                                </label>
                                <label class="form-checkbox-label" style="display: flex; align-items: center; gap: 8px; cursor: pointer; user-select: none;">
                                    <input type="checkbox" id="setting-save-raw-html" style="width: 18px; height: 18px; accent-color: var(--primary);" />
                                    <span>原始 HTML (_raw.html)</span>
                                </label>
                                <label class="form-checkbox-label" style="display: flex; align-items: center; gap: 8px; cursor: pointer; user-select: none; grid-column: 1 / -1;">
                                    <input type="checkbox" id="setting-mp-filename-include-time" style="width: 18px; height: 18px; accent-color: var(--primary);" />
                                    <span>文件名与目录带上发布时间 (标题_YYYY-MM-DD_HHMM)</span>
                                </label>
                            </div>
                            <div class="form-hint">以上输出类型均可按需勾选配置；默认开启：离线 HTML、文章图片、Markdown、结构化数据 (data.json)，其余按需开启（metadata.json 始终保留用于历史索引与 RSS）。</div>
                        </div>
                    </div>
                </div>

                <!-- 抓取配置 -->
                <div class="card">
                    <div class="card-header">
                        <h3 class="card-title">⚙️ 抓取与防封配置</h3>
                    </div>
                    <div class="card-body" style="padding: 0 var(--spacing-md) var(--spacing-md);">
                        <div class="form-group">
                            <label class="form-label" for="setting-delay">请求延迟间隔 (秒)</label>
                            <div style="display: flex; align-items: center; gap: 12px;">
                                <input type="range" id="setting-delay-range" min="0.2" max="5.0" step="0.1" style="flex: 1; accent-color: var(--primary);" oninput="document.getElementById('setting-delay').value = this.value" />
                                <input type="number" class="form-input" id="setting-delay" min="0.2" max="5.0" step="0.1" style="width: 80px;" oninput="document.getElementById('setting-delay-range').value = this.value" />
                            </div>
                            <div class="form-hint" style="color: var(--badge-warning-color);">频率过高极易导致微信号被封禁！建议设置 1.0 秒以上</div>
                        </div>

                        <div class="form-group">
                            <label class="form-label" for="setting-page-size">单页拉取数量</label>
                            <input type="number" class="form-input" id="setting-page-size" min="1" max="20" />
                            <div class="form-hint">每次请求微信服务器拉取的文章条数（建议 5-10 条）</div>
                        </div>

                        <div class="form-group">
                            <label class="form-label" for="setting-max-articles">批量拉取最大上限</label>
                            <input type="number" class="form-input" id="setting-max-articles" min="10" max="500" />
                            <div class="form-hint">一次批量拉取公众号文章的最大数量上限</div>
                        </div>

                        <div class="form-group">
                            <label class="form-label" for="setting-max-retries">最大重试次数</label>
                            <input type="number" class="form-input" id="setting-max-retries" min="0" max="10" />
                            <div class="form-hint">请求失败或超时后的自动重试次数</div>
                        </div>
                    </div>
                </div>

                <!-- 视频号解析配置（公众号版由 mp-mode.js 隐藏） -->
                <div class="card" data-mp-hide>
                    <div class="card-header">
                        <h3 class="card-title">🟢 视频号服务配置</h3>
                    </div>
                    <div class="card-body" style="padding: 0 var(--spacing-md) var(--spacing-md);">
                        <div class="form-group" style="margin-top: var(--spacing-md);">
                            <label class="form-label" for="setting-channels-worker">自定义 Worker 域名 (私有云端)</label>
                            <input type="text" class="form-input" id="setting-channels-worker" placeholder="https://your-worker.your-name.workers.dev" />
                            <div class="form-hint">配置您专属的 Cloudflare Worker 网页中转解析服务，避免共享公共解析站。</div>
                        </div>
                        <div class="form-group" style="margin-top: var(--spacing-md);">
                            <label class="form-label" for="setting-channels-template">视频号文件名模板 (留空使用默认命名)</label>
                            <input type="text" class="form-input" id="setting-channels-template" placeholder="例如：{date}_{author}_{title}_{resolution}" />
                            <div class="form-hint">可用占位符：<code>{date}</code> <code>{datetime}</code> <code>{author}</code> <code>{title}</code> <code>{video_id}</code> <code>{resolution}</code> <code>{duration}</code></div>
                        </div>
                        <div style="display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:var(--spacing-sm);">
                            <div class="form-group">
                                <label class="form-label" for="setting-channels-concurrency">队列并发下载数 (1-4)</label>
                                <input type="number" class="form-input" id="setting-channels-concurrency" min="1" max="4" />
                            </div>
                            <div class="form-group">
                                <label class="form-label" for="setting-channels-retries">断点续传自动重试次数 (0-6)</label>
                                <input type="number" class="form-input" id="setting-channels-retries" min="0" max="6" />
                            </div>
                        </div>
                        <label class="form-checkbox-label" style="display:flex;align-items:center;gap:8px;margin-top:6px;">
                            <input type="checkbox" id="setting-channels-browse-capture" style="width:18px;height:18px;accent-color:var(--primary);" />
                            <span>开启无感浏览捕获池（刷视频号自动收录到「采集与队列」）</span>
                        </label>
                    </div>
                </div>

                <!-- 微信读书中转服务配置（公众号版直连官方，由 mp-mode.js 隐藏） -->
                <div class="card" data-mp-hide>
                    <div class="card-header">
                        <h3 class="card-title">📖 微信读书中转服务配置</h3>
                    </div>
                    <div class="card-body" style="padding: 0 var(--spacing-md) var(--spacing-md);">
                        <div class="form-group" style="margin-top: var(--spacing-md);">
                            <label class="form-label" for="setting-weread-url">中转服务地址 (weread_platform_url)</label>
                            <input type="text" class="form-input" id="setting-weread-url" placeholder="https://weread.111965.xyz" />
                            <div class="form-hint">默认为公共中转站。如遇频繁限流或超时，可自建 we-mp-rss 并在填入私有服务地址（如 http://IP:8080）。</div>
                        </div>
                    </div>
                </div>

                <div class="card" data-mp-hide>
                    <div class="card-header"><h3 class="card-title">媒体保存方式</h3></div>
                    <label class="form-checkbox-label" style="display:flex;align-items:center;gap:8px"><input type="checkbox" id="setting-media-text"><span>同时保存文案</span></label>
                    <label class="form-checkbox-label" style="display:flex;align-items:center;gap:8px;margin-top:8px"><input type="checkbox" id="setting-media-folders"><span>是否使用文件夹下载</span></label>
                    <label class="form-checkbox-label" style="display:flex;align-items:center;gap:8px;margin-top:8px"><input type="checkbox" id="setting-xhs-html"><span>小红书同时生成离线 HTML 阅读页</span></label>
                    <label class="form-checkbox-label" style="display:flex;align-items:center;gap:8px;margin-top:8px"><input type="checkbox" id="setting-douyin-bgm"><span>抖音图集同时下载背景音乐 (bgm.mp3)</span></label>
                    <p class="form-hint">默认只保存媒体，单视频直接放入本平台下载总目录；勾选文件夹选项后按作者归类。图集保留图片包，公众号文章格式不变。</p>
                </div>

                <!-- B站下载配置（公众号版由 mp-mode.js 隐藏） -->
                <div class="card" data-mp-hide>
                    <div class="card-header">
                        <h3 class="card-title">📺 Bilibili 下载配置</h3>
                    </div>
                    <div class="card-body" style="padding: 0 var(--spacing-md) var(--spacing-md);">
                        <div class="form-group" style="margin-top: var(--spacing-md);">
                            <label class="form-label" for="setting-bili-quality">默认视频分辨率</label>
                            <select class="form-input" id="setting-bili-quality">
                                <option value="vip">1080P 高码率 / 4K (需要登录大会员账号)</option>
                                <option value="1080p">1080P 普通 (需要登录普通账号)</option>
                                <option value="720p">720P 高清 (未登录默认)</option>
                                <option value="360p">360P 标清 (省流/防卡顿)</option>
                            </select>
                            <div class="form-hint">未登录状态下，即便选择 1080P/4K，B站 接口也会降级返回 720P。</div>
                        </div>

                        <div class="form-group" style="display: flex; flex-wrap: wrap; gap: 24px; margin-top: var(--spacing-md);">
                            <label class="form-checkbox-label" style="display: flex; align-items: center; gap: 8px; cursor: pointer; user-select: none;">
                                <input type="checkbox" id="setting-bili-danmaku" style="width: 18px; height: 18px; accent-color: var(--primary);" />
                                <span>下载弹幕并转为 ASS 轴</span>
                            </label>
                            <label class="form-checkbox-label" style="display: flex; align-items: center; gap: 8px; cursor: pointer; user-select: none;">
                                <input type="checkbox" id="setting-bili-subtitle" style="width: 18px; height: 18px; accent-color: var(--primary);" />
                                <span>下载内置字幕并转为 SRT</span>
                            </label>
                            <label class="form-checkbox-label" style="display: flex; align-items: center; gap: 8px; cursor: pointer; user-select: none;">
                                <input type="checkbox" id="setting-bili-poster" style="width: 18px; height: 18px; accent-color: var(--primary);" />
                                <span>同时下载视频封面图 (-poster.jpg)</span>
                            </label>
                        </div>
                    </div>
                </div>

                <!-- RSS 订阅配置 -->
                <div class="card">
                    <div class="card-header">
                        <h3 class="card-title">📡 RSS 订阅时间段配置</h3>
                    </div>
                    <div class="card-body" style="padding: 0 var(--spacing-md) var(--spacing-md);">
                        <!-- 时间配置 — 控制整体自动抓取，始终可见 -->
                        <div style="display: flex; gap: 16px; margin-top: var(--spacing-md);">
                            <div class="form-group" style="flex: 1;">
                                <label class="form-label" for="setting-rss-start-hour">开始时间</label>
                                <div style="display: flex; gap: 8px;">
                                    <select class="form-input" id="setting-rss-start-hour" style="min-width: 0;">
                                        ${startOptions}
                                    </select>
                                    <select class="form-input" id="setting-rss-start-minute" style="min-width: 0;">
                                        ${minuteOptions}
                                    </select>
                                </div>
                                <div class="form-hint">自动采集开始时间，支持分钟</div>
                            </div>
                            <div class="form-group" style="flex: 1;">
                                <label class="form-label" for="setting-rss-end-hour">结束时间</label>
                                <div style="display: flex; gap: 8px;">
                                    <select class="form-input" id="setting-rss-end-hour" style="min-width: 0;" onchange="SettingsPage.syncRssEndMinute()">
                                        ${endOptions}
                                    </select>
                                    <select class="form-input" id="setting-rss-end-minute" style="min-width: 0;">
                                        ${minuteOptions}
                                    </select>
                                </div>
                                <div class="form-hint">自动采集结束时间，24 点仅支持 00 分</div>
                            </div>
                        </div>
                        <div class="form-hint" style="margin-top: 8px;">默认 00:00 到 24:00 整天采集，只有在设置的时间范围内才会执行 RSS 自动采集</div>

                        <hr style="border: 0; border-top: 1px solid var(--border-color); margin: var(--spacing-md) 0;" />

                        <!-- 全局分时间段抓取间隔配置 -->
                        <div class="form-group">
                            <label class="form-checkbox-label" style="display: flex; align-items: center; gap: 8px; cursor: pointer; user-select: none;">
                                <input type="checkbox" id="setting-rss-schedules-enabled" onchange="SettingsPage.toggleRssSchedules()" style="width: 18px; height: 18px; accent-color: var(--primary);" />
                                <span>启用全局分时间段抓取间隔</span>
                            </label>
                            <div class="form-hint">对未单独配置分时段的订阅生效，可实现白天/工作时段快速抓取、夜间低频抓取（支持跨午夜如 22:00-08:00）</div>
                        </div>
                        <div id="setting-rss-schedules-panel" class="collapsible-panel">
                            <div class="collapsible-inner">
                                <div style="margin-top: 10px; padding: 12px; border: 1px solid var(--border-color); border-radius: var(--radius-md); background: var(--bg-glass);">
                                    <div style="display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-bottom: 10px;">
                                        <span style="font-size: 0.8rem; color: var(--text-muted);">快捷模板：</span>
                                        <button type="button" class="btn btn-secondary btn-sm" style="padding: 3px 8px; font-size: 0.75rem;" onclick="SettingsPage.applyRssSchedulePreset('day_night')">白天快 / 夜间慢</button>
                                        <button type="button" class="btn btn-secondary btn-sm" style="padding: 3px 8px; font-size: 0.75rem;" onclick="SettingsPage.applyRssSchedulePreset('work_hours')">上班时段快速</button>
                                    </div>
                                    <div id="setting-rss-schedule-rows" style="display: flex; flex-direction: column; gap: 8px;"></div>
                                    <div style="margin-top: 10px;">
                                        <button type="button" class="btn btn-secondary btn-sm" onclick="SettingsPage.addRssScheduleRow()">+ 添加时间段</button>
                                    </div>
                                </div>
                            </div>
                        </div>

                        <hr style="border: 0; border-top: 1px solid var(--border-color); margin: var(--spacing-md) 0;" />

                        <!-- 上传开关 + 上传配置 — 仅控制上传行为 -->
                        <div class="form-group">
                            <label class="form-checkbox-label" style="display: flex; align-items: center; gap: 8px; cursor: pointer; user-select: none;">
                                <input type="checkbox" id="setting-rss-upload-enabled" onchange="SettingsPage.toggleRssUpload()" style="width: 18px; height: 18px; accent-color: var(--primary);" />
                                <span>RSS 新文章上传到服务器</span>
                            </label>
                            <div class="form-hint">开启后自动抓取下载成功时上传新文章到指定接口</div>
                        </div>
                        <div id="setting-rss-upload-panel" class="collapsible-panel">
                            <div class="collapsible-inner">
                                <div class="form-group" style="margin-top: var(--spacing-md);">
                                    <label class="form-label" for="setting-device-id">设备 ID (deviceId)</label>
                                    <input type="text" class="form-input" id="setting-device-id" placeholder="请输入设备 ID..." />
                                    <div class="form-hint">RSS 上传接口 payload 中的 deviceId 配置</div>
                                </div>
                                <div class="form-group">
                                    <label class="form-label" for="setting-rss-upload-url">上传接口地址</label>
                                    <input type="url" class="form-input" id="setting-rss-upload-url" placeholder="https://example.com/api/data/gzhAdd" />
                                    <div class="form-hint">接口接收 articles 与 deviceId；正文 content 会以 base64 字符串上传</div>
                                </div>
                            </div>
                        </div>
                    </div>
                </div>

                <!-- RSS Feed 输出服务与外部访问配置 -->
                <div class="card">
                    <div class="card-header">
                        <h3 class="card-title">🌐 RSS Feed 订阅服务与公网安全</h3>
                    </div>
                    <div class="card-body" style="padding: 0 var(--spacing-md) var(--spacing-md);">
                        <div class="form-group" style="margin-top: var(--spacing-md);">
                            <label class="form-label" for="setting-rss-base-url">对外基准地址 (RSS_BASE_URL)</label>
                            <input type="url" class="form-input" id="setting-rss-base-url" placeholder="例如：https://rss.example.com （反代后的外部域名，留空则自动跟随当前访问地址）" />
                            <div class="form-hint">当使用 Lucky / Nginx 反向代理时，请填写外部访问的完整协议与域名。配置后，前端弹出的 RSS 复制地址与 XML 内容中的图片附件链接将始终使用此基准地址。</div>
                        </div>
                        <div class="form-group" style="margin-top: var(--spacing-md);">
                            <label class="form-label" for="setting-rss-token">RSS 订阅安全令牌 (RSS_TOKEN)</label>
                            <input type="text" class="form-input" id="setting-rss-token" placeholder="自定义安全令牌密钥（留空则公开可读）" />
                            <div class="form-hint">设置后，RSS 订阅接口必须附加 ?token=xxx 才能拉取内容。前端复制订阅链接时会自动携带该令牌。</div>
                        </div>
                    </div>
                </div>
            </div>

            ${typeof AdminUsers !== 'undefined' ? AdminUsers.renderCard() : ''}

            <div class="card" style="margin-top: var(--spacing-lg);">
                <div class="card-body" style="display: flex; justify-content: space-between; align-items: center;">
                    <div style="color: var(--text-muted); font-size: 0.88rem;">
                        💡 修改后的配置将在下一次抓取/下载任务中生效。
                    </div>
                    <div class="btn-group">
                        <button class="btn btn-secondary" onclick="SettingsPage.resetDefaults()">恢复默认</button>
                        <button class="btn btn-primary" onclick="SettingsPage.saveSettings()">💾 保存设置</button>
                    </div>
                </div>
            </div>
        `;
    },

    async init() {
        await this.loadSettings();
        if (typeof AdminUsers !== 'undefined' && AdminUsers.visible()) {
            AdminUsers.init();
        }
    },

    /** SPA 路由复用缓存页时调用，重新从后端拉取最新设置 */
    async onShow() {
        await this.loadSettings();
        if (typeof AdminUsers !== 'undefined' && AdminUsers.visible()) {
            AdminUsers.init();
        }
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
            this.populateUI(data);
        } catch (err) {
            Toast.error('加载系统配置失败');
        }
    },

    populateUI(data) {
        const dirInput = document.getElementById('setting-download-dir');
        const concurrentInput = document.getElementById('setting-concurrent');
        const saveHtmlCheck = document.getElementById('setting-save-html');
        const saveImagesCheck = document.getElementById('setting-save-images');
        const saveVideosCheck = document.getElementById('setting-save-videos');
        const saveMarkdownCheck = document.getElementById('setting-save-markdown');
        const savePdfCheck = document.getElementById('setting-save-pdf');
        const saveTextCheck = document.getElementById('setting-save-text');
        const saveRawHtmlCheck = document.getElementById('setting-save-raw-html');
        const saveDataJsonCheck = document.getElementById('setting-save-data-json');
        const mpFilenameTimeCheck = document.getElementById('setting-mp-filename-include-time');
        const delayRange = document.getElementById('setting-delay-range');
        const delayInput = document.getElementById('setting-delay');
        const pageSizeInput = document.getElementById('setting-page-size');
        const maxArticlesInput = document.getElementById('setting-max-articles');
        const maxRetriesInput = document.getElementById('setting-max-retries');
        const chWorkerInput = document.getElementById('setting-channels-worker');
        const wereadUrlInput = document.getElementById('setting-weread-url');
        const deviceIdInput = document.getElementById('setting-device-id');
        const rssStartHour = document.getElementById('setting-rss-start-hour');
        const rssStartMinute = document.getElementById('setting-rss-start-minute');
        const rssEndHour = document.getElementById('setting-rss-end-hour');
        const rssEndMinute = document.getElementById('setting-rss-end-minute');
        const rssSchedulesEnabled = document.getElementById('setting-rss-schedules-enabled');
        const rssUploadEnabled = document.getElementById('setting-rss-upload-enabled');
        const rssUploadUrl = document.getElementById('setting-rss-upload-url');
        const rssBaseUrl = document.getElementById('setting-rss-base-url');
        const rssToken = document.getElementById('setting-rss-token');
        
        const biliQuality = document.getElementById('setting-bili-quality');
        const biliDanmaku = document.getElementById('setting-bili-danmaku');
        const biliSubtitle = document.getElementById('setting-bili-subtitle');
        const biliPoster = document.getElementById('setting-bili-poster');

        const mediaText = document.getElementById('setting-media-text');
        if (mediaText) mediaText.checked = data.save_media_text === true;
        const mediaFolders = document.getElementById('setting-media-folders');
        if(mediaFolders)mediaFolders.checked = data.media_use_folders === true;
        const xhsHtml = document.getElementById('setting-xhs-html');
        if (xhsHtml) xhsHtml.checked = data.save_xhs_html === true;
        const douyinBgm = document.getElementById('setting-douyin-bgm');
        if (douyinBgm) douyinBgm.checked = data.save_douyin_bgm !== false;
        if (dirInput) dirInput.value = data.download_dir || '';
        if (concurrentInput) concurrentInput.value = data.concurrent_downloads || 1;
        if (saveHtmlCheck) saveHtmlCheck.checked = data.save_html !== false;
        if (saveImagesCheck) saveImagesCheck.checked = data.auto_save_images !== false;
        if (saveMarkdownCheck) saveMarkdownCheck.checked = data.save_markdown !== false;
        if (savePdfCheck) savePdfCheck.checked = data.save_pdf === true;
        if (saveVideosCheck) saveVideosCheck.checked = data.auto_save_videos === true;
        if (saveTextCheck) saveTextCheck.checked = data.save_text === true;
        if (saveRawHtmlCheck) saveRawHtmlCheck.checked = data.save_raw_html === true;
        if (saveDataJsonCheck) saveDataJsonCheck.checked = data.save_data_json !== false;
        if (mpFilenameTimeCheck) mpFilenameTimeCheck.checked = data.mp_filename_include_time === true;
        if (delayInput) delayInput.value = data.request_delay || 0.8;
        if (delayRange) delayRange.value = data.request_delay || 0.8;
        if (pageSizeInput) pageSizeInput.value = data.page_size || 10;
        if (maxArticlesInput) maxArticlesInput.value = data.max_articles || 50;
        if (maxRetriesInput) maxRetriesInput.value = data.max_retries || 3;
        if (chWorkerInput) chWorkerInput.value = data.custom_channels_worker || '';
        const chTmplInput = document.getElementById('setting-channels-template');
        if (chTmplInput) chTmplInput.value = data.channels_filename_template || '';
        const chConcInput = document.getElementById('setting-channels-concurrency');
        if (chConcInput) chConcInput.value = data.channels_download_concurrency || 2;
        const chRetryInput = document.getElementById('setting-channels-retries');
        if (chRetryInput) chRetryInput.value = data.channels_download_retries !== undefined ? data.channels_download_retries : 3;
        const chBrowseCheck = document.getElementById('setting-channels-browse-capture');
        if (chBrowseCheck) chBrowseCheck.checked = data.channels_browse_capture !== false;
        if (wereadUrlInput) wereadUrlInput.value = data.weread_platform_url || 'https://weread.111965.xyz';
        if (deviceIdInput) deviceIdInput.value = data.device_id || '公众号_caiji100';
        if (rssStartHour) rssStartHour.value = data.rss_start_hour !== undefined ? data.rss_start_hour : 0;
        if (rssStartMinute) rssStartMinute.value = data.rss_start_minute !== undefined ? data.rss_start_minute : 0;
        if (rssEndHour) rssEndHour.value = data.rss_end_hour !== undefined ? data.rss_end_hour : 24;
        if (rssEndMinute) rssEndMinute.value = data.rss_end_minute !== undefined ? data.rss_end_minute : 0;
        this.rssIntervalSchedules = Array.isArray(data.rss_interval_schedules)
            ? data.rss_interval_schedules.map(r => ({
                start: r.start || '08:00',
                end: r.end === '24:00' ? '00:00' : (r.end || '22:00'),
                interval_minutes: parseInt(r.interval_minutes, 10) || 60,
            }))
            : [];
        if (rssSchedulesEnabled) rssSchedulesEnabled.checked = !!data.rss_interval_schedules_enabled;
        if (rssUploadEnabled) rssUploadEnabled.checked = data.rss_upload_enabled !== undefined ? !!data.rss_upload_enabled : false;
        if (rssUploadUrl) rssUploadUrl.value = data.rss_upload_url || '';
        if (rssBaseUrl) rssBaseUrl.value = data.rss_base_url || '';
        if (rssToken) rssToken.value = data.rss_token || '';
        
        if (biliQuality) biliQuality.value = data.bili_video_quality || '1080p';
        if (biliDanmaku) biliDanmaku.checked = data.media_bili_danmaku === true;
        if (biliSubtitle) biliSubtitle.checked = data.media_bili_subtitle === true;
        if (biliPoster) biliPoster.checked = data.media_bili_poster === true;
        this.renderRssScheduleRows();
        this.toggleRssSchedules(true);
        this.toggleRssUpload(true);
        this.syncRssEndMinute();
    },

    formatRssIntervalOption(minutes) {
        const m = Math.max(1, parseInt(minutes, 10) || 60);
        const jitter = Math.max(1, Math.round(m * 0.25));
        const min = Math.max(1, m - jitter);
        const max = m + jitter;
        const fmtDur = (v) => {
            if (v < 60) return `${v} 分钟`;
            const h = v / 60;
            return `${Number.isInteger(h) ? h : Number(h.toFixed(1))} 小时`;
        };
        const range = max <= 180 ? `约 ${min}-${max} 分钟随机` : `约 ${fmtDur(min)} - ${fmtDur(max)} 随机`;
        const prefix = m <= 15 ? '⚡ ' : '';
        return `${prefix}每 ${fmtDur(m)} (${range})`;
    },

    syncRssSchedulesFromDom() {
        const container = document.getElementById('setting-rss-schedule-rows');
        if (!container) return;
        const rows = container.querySelectorAll('.setting-rss-schedule-row');
        if (!rows.length) return;
        this.rssIntervalSchedules = Array.from(rows).map(row => ({
            start: row.querySelector('.setting-rss-rule-start')?.value || '08:00',
            end: row.querySelector('.setting-rss-rule-end')?.value || '22:00',
            interval_minutes: parseInt(row.querySelector('.setting-rss-rule-interval')?.value, 10) || 60,
        }));
    },

    renderRssScheduleRows() {
        const container = document.getElementById('setting-rss-schedule-rows');
        if (!container) return;
        if (!this.rssIntervalSchedules.length) {
            container.innerHTML = '<div style="font-size: 0.8rem; color: var(--text-muted);">暂无时间段，点击下方添加或使用快捷模板</div>';
            return;
        }
        const baseOptions = [5, 10, 15, 30, 60, 120, 180, 240, 360, 720, 1440];
        container.innerHTML = this.rssIntervalSchedules.map((rule, idx) => {
            const val = parseInt(rule.interval_minutes, 10) || 60;
            const opts = (baseOptions.includes(val) ? baseOptions : [...baseOptions, val].sort((a, b) => a - b))
                .map(m => `<option value="${m}" ${m === val ? 'selected' : ''}>${this.formatRssIntervalOption(m)}</option>`)
                .join('');
            const startVal = String(rule.start || '08:00').replace(/"/g, '&quot;');
            const endVal = String(rule.end || '22:00').replace(/"/g, '&quot;');
            return `
                <div class="setting-rss-schedule-row" style="display: flex; align-items: center; gap: 8px; flex-wrap: wrap;">
                    <input type="time" class="form-input setting-rss-rule-start" value="${startVal}" style="width: 112px; padding: 4px 8px; font-size: 0.84rem;" />
                    <span style="color: var(--text-muted); font-size: 0.84rem;">至</span>
                    <input type="time" class="form-input setting-rss-rule-end" value="${endVal}" style="width: 112px; padding: 4px 8px; font-size: 0.84rem;" />
                    <select class="form-input setting-rss-rule-interval" style="flex: 1; min-width: 165px; padding: 4px 8px; font-size: 0.84rem;">
                        ${opts}
                    </select>
                    <button type="button" class="btn btn-secondary btn-sm" style="padding: 4px 8px; font-size: 0.78rem;" onclick="SettingsPage.removeRssScheduleRow(${idx})" title="删除该时间段">✕</button>
                </div>
            `;
        }).join('');
    },

    _setCollapsibleOpen(panel, open, immediate = false) {
        if (!panel) return;
        if (immediate) {
            panel.classList.add('no-transition');
            panel.classList.toggle('is-open', !!open);
            void panel.offsetHeight;
            panel.classList.remove('no-transition');
        } else {
            panel.classList.toggle('is-open', !!open);
        }
    },

    toggleRssSchedules(immediate = false) {
        const enabledEl = document.getElementById('setting-rss-schedules-enabled');
        const panel = document.getElementById('setting-rss-schedules-panel');
        if (!panel) return;
        const checked = !!(enabledEl && enabledEl.checked);
        if (checked && this.rssIntervalSchedules.length === 0) {
            this.rssIntervalSchedules = [
                { start: '08:00', end: '22:00', interval_minutes: 15 },
                { start: '22:00', end: '08:00', interval_minutes: 120 },
            ];
            this.renderRssScheduleRows();
        }
        this._setCollapsibleOpen(panel, checked, immediate);
    },

    addRssScheduleRow() {
        this.syncRssSchedulesFromDom();
        if (this.rssIntervalSchedules.length >= 12) {
            Toast.warning('最多支持配置 12 个时间段');
            return;
        }
        this.rssIntervalSchedules.push({ start: '08:00', end: '22:00', interval_minutes: 30 });
        this.renderRssScheduleRows();
    },

    removeRssScheduleRow(idx) {
        this.syncRssSchedulesFromDom();
        if (idx >= 0 && idx < this.rssIntervalSchedules.length) {
            this.rssIntervalSchedules.splice(idx, 1);
            this.renderRssScheduleRows();
        }
    },

    applyRssSchedulePreset(type) {
        if (type === 'work_hours') {
            this.rssIntervalSchedules = [
                { start: '09:00', end: '18:00', interval_minutes: 10 },
                { start: '18:00', end: '09:00', interval_minutes: 120 },
            ];
        } else {
            this.rssIntervalSchedules = [
                { start: '08:00', end: '22:00', interval_minutes: 15 },
                { start: '22:00', end: '08:00', interval_minutes: 120 },
            ];
        }
        this.renderRssScheduleRows();
    },

    collectRssSchedules() {
        this.syncRssSchedulesFromDom();
        return this.rssIntervalSchedules.map(r => ({
            start: r.start,
            end: r.end,
            interval_minutes: Math.max(1, parseInt(r.interval_minutes, 10) || 60),
        }));
    },


    toggleRssUpload(immediate = false) {
        const rssUploadEnabled = document.getElementById('setting-rss-upload-enabled');
        const panel = document.getElementById('setting-rss-upload-panel');
        if (!panel) return;
        this._setCollapsibleOpen(panel, !!(rssUploadEnabled && rssUploadEnabled.checked), immediate);
    },


    syncRssEndMinute() {
        const rssEndHour = document.getElementById('setting-rss-end-hour');
        const rssEndMinute = document.getElementById('setting-rss-end-minute');
        if (!rssEndHour || !rssEndMinute) return;

        if (parseInt(rssEndHour.value) === 24) {
            rssEndMinute.value = '0';
            rssEndMinute.disabled = true;
        } else {
            rssEndMinute.disabled = false;
        }
    },



    async saveSettings() {
        const dirInput = document.getElementById('setting-download-dir');
        const concurrentInput = document.getElementById('setting-concurrent');
        const saveHtmlCheck = document.getElementById('setting-save-html');
        const saveImagesCheck = document.getElementById('setting-save-images');
        const saveVideosCheck = document.getElementById('setting-save-videos');
        const saveMarkdownCheck = document.getElementById('setting-save-markdown');
        const savePdfCheck = document.getElementById('setting-save-pdf');
        const saveTextCheck = document.getElementById('setting-save-text');
        const saveRawHtmlCheck = document.getElementById('setting-save-raw-html');
        const saveDataJsonCheck = document.getElementById('setting-save-data-json');
        const delayInput = document.getElementById('setting-delay');
        const pageSizeInput = document.getElementById('setting-page-size');
        const maxArticlesInput = document.getElementById('setting-max-articles');
        const maxRetriesInput = document.getElementById('setting-max-retries');
        const chWorkerInput = document.getElementById('setting-channels-worker');
        const wereadUrlInput = document.getElementById('setting-weread-url');
        const deviceIdInput = document.getElementById('setting-device-id');
        const rssStartHour = document.getElementById('setting-rss-start-hour');
        const rssStartMinute = document.getElementById('setting-rss-start-minute');
        const rssEndHour = document.getElementById('setting-rss-end-hour');
        const rssEndMinute = document.getElementById('setting-rss-end-minute');
        const rssSchedulesEnabled = document.getElementById('setting-rss-schedules-enabled');
        const rssUploadEnabled = document.getElementById('setting-rss-upload-enabled');
        const rssUploadUrl = document.getElementById('setting-rss-upload-url');
        const rssBaseUrl = document.getElementById('setting-rss-base-url');
        const rssToken = document.getElementById('setting-rss-token');
        
        const biliQuality = document.getElementById('setting-bili-quality');
        const biliDanmaku = document.getElementById('setting-bili-danmaku');
        const biliSubtitle = document.getElementById('setting-bili-subtitle');

        const request_delay = parseFloat(delayInput.value);
        if (isNaN(request_delay) || request_delay < 0.1) {
            Toast.warning('延迟时间输入不合法，最小为 0.1 秒');
            return;
        }

        const collectedSchedules = this.collectRssSchedules();
        if (rssSchedulesEnabled && rssSchedulesEnabled.checked) {
            if (!collectedSchedules.length) {
                Toast.warning('请至少保留一条分时间段规则，或关闭全局分时间段开关');
                return;
            }
            if (collectedSchedules.some(r => !r.start || !r.end || r.start === r.end)) {
                Toast.warning('请确保每条分时间段的开始和结束时间完整且不相同');
                return;
            }
        }

        const hasAnyFormat = [
            saveHtmlCheck,
            saveImagesCheck,
            saveMarkdownCheck,
            savePdfCheck,
            saveVideosCheck,
            saveTextCheck,
            saveRawHtmlCheck,
            saveDataJsonCheck,
        ].some(el => el && el.checked);
        if (!hasAnyFormat) {
            Toast.warning('请至少选择一种公众号下载类型');
            return;
        }

        const settings = {
            ...this.settings,
            download_dir: dirInput.value.trim(),
            concurrent_downloads: parseInt(concurrentInput.value) || 1,
            save_html: saveHtmlCheck ? saveHtmlCheck.checked : true,
            auto_save_images: saveImagesCheck ? saveImagesCheck.checked : true,
            auto_save_videos: saveVideosCheck ? saveVideosCheck.checked : false,
            save_markdown: saveMarkdownCheck ? saveMarkdownCheck.checked : true,
            save_pdf: savePdfCheck ? savePdfCheck.checked : false,
            save_text: saveTextCheck ? saveTextCheck.checked : false,
            save_raw_html: saveRawHtmlCheck ? saveRawHtmlCheck.checked : false,
            save_data_json: saveDataJsonCheck ? saveDataJsonCheck.checked : true,
            mp_filename_include_time: document.getElementById('setting-mp-filename-include-time')?.checked === true,
            request_delay: request_delay,
            page_size: parseInt(pageSizeInput.value) || 10,
            max_articles: parseInt(maxArticlesInput.value) || 50,
            max_retries: parseInt(maxRetriesInput.value) || 3,
            custom_channels_worker: chWorkerInput ? chWorkerInput.value.trim() : '',
            channels_filename_template: document.getElementById('setting-channels-template')?.value.trim() || '',
            channels_download_concurrency: Math.max(1, Math.min(4, parseInt(document.getElementById('setting-channels-concurrency')?.value, 10) || 2)),
            channels_download_retries: Math.max(0, Math.min(6, parseInt(document.getElementById('setting-channels-retries')?.value, 10) || 0)),
            channels_browse_capture: document.getElementById('setting-channels-browse-capture')?.checked !== false,
            weread_platform_url: (wereadUrlInput ? wereadUrlInput.value.trim() : '') || 'https://weread.111965.xyz',
            device_id: deviceIdInput ? (deviceIdInput.value.trim() || '公众号_caiji100') : '公众号_caiji100',
            rss_start_hour: rssStartHour ? parseInt(rssStartHour.value) : 0,
            rss_start_minute: rssStartMinute ? parseInt(rssStartMinute.value) : 0,
            rss_end_hour: rssEndHour ? parseInt(rssEndHour.value) : 24,
            rss_end_minute: rssEndMinute && !rssEndMinute.disabled ? parseInt(rssEndMinute.value) : 0,
            rss_interval_schedules_enabled: rssSchedulesEnabled ? rssSchedulesEnabled.checked : false,
            rss_interval_schedules: collectedSchedules,
            rss_upload_enabled: rssUploadEnabled ? rssUploadEnabled.checked : false,
            rss_upload_url: rssUploadUrl ? rssUploadUrl.value.trim() : '',
            rss_base_url: rssBaseUrl ? rssBaseUrl.value.trim() : '',
            rss_token: rssToken ? rssToken.value.trim() : '',
            bili_video_quality: biliQuality ? biliQuality.value : '1080p',
            save_media_text: document.getElementById('setting-media-text')?.checked === true,
            media_use_folders: document.getElementById('setting-media-folders')?.checked === true,
            save_xhs_html: document.getElementById('setting-xhs-html')?.checked === true,
            save_douyin_bgm: document.getElementById('setting-douyin-bgm')?.checked !== false,
            media_bili_danmaku: biliDanmaku ? biliDanmaku.checked : false,
            media_bili_subtitle: biliSubtitle ? biliSubtitle.checked : false,
            media_bili_poster: document.getElementById('setting-bili-poster')?.checked === true,
            bili_download_danmaku: biliDanmaku ? biliDanmaku.checked : false,
            bili_download_subtitle: biliSubtitle ? biliSubtitle.checked : false,
        };

        try {
            await API.settings.save(settings);
            if(typeof LinkWorkspace!=='undefined')LinkWorkspace.preferencesChanged(settings);
            Toast.success('设置已保存');
            this.settings = settings;
        } catch (err) {
            // Error handled by API wrapper
        }
    },



    async resetDefaults() {
        Modal.confirm('恢复默认设置', '确定要将所有配置项恢复为系统默认吗？', async () => {
            const defaults = {
                download_dir: '',
                page_size: 10,
                max_articles: 50,
                max_retries: 3,
                request_delay: 0.8,
                concurrent_downloads: 1,
                save_html: true,
                auto_save_images: true,
                save_markdown: true,
                save_pdf: false,
                auto_save_videos: false,
                save_text: false,
                save_raw_html: false,
                save_data_json: true,
                mp_filename_include_time: false,
                device_id: '公众号_caiji100',
                rss_start_hour: 0,
                rss_start_minute: 0,
                rss_end_hour: 24,
                rss_end_minute: 0,
                rss_interval_schedules_enabled: false,
                rss_interval_schedules: [],
                rss_upload_enabled: false,
                rss_upload_url: '',
                rss_base_url: '',
                rss_token: '',
                bili_video_quality: '1080p',
                save_media_text: false,
                media_use_folders: false,
                save_xhs_html: false,
                save_douyin_bgm: true,
                media_bili_danmaku: false,
                media_bili_subtitle: false,
                media_bili_poster: false,
                bili_download_danmaku: false,
                bili_download_subtitle: false,
                channels_filename_template: '',
                channels_download_concurrency: 2,
                channels_download_retries: 3,
                channels_browse_capture: true,
            };
            try {
                await API.settings.save(defaults);
                if(typeof LinkWorkspace!=='undefined')LinkWorkspace.preferencesChanged(defaults);
                Toast.success('设置已重置为默认值');
                await this.loadSettings();
            } catch (err) {
                // error handled
            }
        });
    },
};
