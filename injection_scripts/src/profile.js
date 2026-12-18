/**
 * @file 用户主页
 */
(() => {
  if (typeof window !== "undefined") {
    if (window.__wx_profile_inited__) return;
    window.__wx_profile_inited__ = true;
  }

  insert_channels_style();

  // 解决主页加载时 my_username 初始化的竞态条件
  var my_username = typeof __wx_username !== "undefined" ? __wx_username : "";

  // 缓存当前页面已加载的 feeds 和原始 objects 数据，及最后的 lastBuffer 游标
  let cachedFeeds = [];
  let cachedRawObjects = [];
  let pageLastBuffer = "";
  let activeUsername = "";
  let lastWechatProfileUsername = "";
  let fallbackTimer = null;
  let mountDebounceTimer = null;

  function __wx_remove_node(el) {
    if (!el) return;
    if (typeof el.remove === "function") {
      el.remove();
    } else if (el.parentNode) {
      el.parentNode.removeChild(el);
    }
  }

  function __wx_get_vue_app() {
    if (typeof window !== "undefined" && window.__wx_liteapp_app__) {
      return window.__wx_liteapp_app__;
    }
    var appEl = typeof document !== "undefined" ? document.getElementById("app") : null;
    return (appEl && appEl.__vue_app__) || null;
  }

  function __wx_get_vue_route() {
    var app = __wx_get_vue_app();
    var props = app && app.config && app.config.globalProperties;
    if (!props) return null;
    return props.$route || (props.$router && props.$router.currentRoute && props.$router.currentRoute.value) || null;
  }

  function __wx_is_profile_route() {
    if (typeof window !== "undefined" && window.location && window.location.pathname === "/web/pages/profile") {
      return true;
    }
    var route = __wx_get_vue_route();
    if (route) {
      if (route.name === "FinderProfile" || route.name === "FinderMpProfile") {
        return true;
      }
      if (typeof route.path === "string" && /^\/(mp_)?profile\b/i.test(route.path)) {
        return true;
      }
    }
    var pathname = (typeof window !== "undefined" && window.location && window.location.pathname) || "";
    var hash = (typeof window !== "undefined" && window.location && window.location.hash) || "";
    if (/\/(mp_)?profile\b/i.test(pathname) || /\/(mp_)?profile\b/i.test(hash)) {
      return true;
    }
    return false;
  }

  function __wx_find_opr_area() {
    if (typeof document === "undefined") return null;
    return document.querySelector(".opr-area") || document.querySelector('[class*="opr-area"]');
  }

  function __wx_is_profile_page() {
    return __wx_is_profile_route() || !!__wx_find_opr_area();
  }

  function __wx_get_route_username() {
    var route = __wx_get_vue_route();
    if (route) {
      var q = route.query || {};
      var p = route.params || {};
      if (__wx_is_profile_route() || q.username || p.username) {
        var ru = q.username || p.username || q.finderUsername;
        if (ru) return ru;
      }
    }
    var href = (typeof window !== "undefined" && window.location && window.location.href) || "";
    if (href && typeof WXU !== "undefined" && typeof WXU.get_queries === "function") {
      var queries = WXU.get_queries(href);
      if (queries && queries.username) return queries.username;
    }
    return null;
  }

  function resetAuthorCacheIfNeeded(username) {
    if (!username) return;
    if (activeUsername && activeUsername !== username) {
      cachedFeeds = [];
      cachedRawObjects = [];
      pageLastBuffer = "";
    }
    activeUsername = username;
  }

  if (typeof WXU !== "undefined" && WXU.onUserFeedsLoaded) {
    WXU.onUserFeedsLoaded((data) => {
      if (typeof window !== "undefined" && window.__wx_internal_user_page_calls__ > 0) {
        return;
      }
      let rawList = [];
      let buf = "";
      if (Array.isArray(data)) {
        rawList = data;
      } else if (data && Array.isArray(data.feeds)) {
        rawList = data.feeds;
        buf = data.lastBuffer || "";
      }

      let loadedUsername = (data && !Array.isArray(data) && data.username) || "";
      if (!loadedUsername && data && data.raw && data.raw.contact && data.raw.contact.username) {
        loadedUsername = data.raw.contact.username;
      }
      if (!loadedUsername && rawList[0] && rawList[0].contact && rawList[0].contact.username) {
        loadedUsername = rawList[0].contact.username;
      }
      if (loadedUsername) {
        lastWechatProfileUsername = loadedUsername;
      }

      const routeUsername = __wx_get_route_username();
      if (!__wx_is_profile_page()) {
        return;
      }
      if (routeUsername && loadedUsername && routeUsername !== loadedUsername) {
        return;
      }
      const targetUsername = routeUsername || loadedUsername;
      if (targetUsername) {
        resetAuthorCacheIfNeeded(targetUsername);
      }

      if (buf) {
        pageLastBuffer = buf;
      }

      rawList.forEach((obj) => {
        const feed = WXU.format_feed(obj);
        if (feed && feed.type !== "live") {
          if (!cachedFeeds.some((f) => f.id === feed.id)) {
            cachedFeeds.push(feed);
            cachedRawObjects.push(obj);
          }
        }
      });

      __wx_schedule_mount();
    });
  }

  /**
   * --- 悬浮进度提示卡 (ProgressCard) ---
   */
  let $progressCard = null;
  function showProgressCard(title, text) {
    if (!$progressCard) {
      $progressCard = document.createElement("div");
      $progressCard.style.cssText = `
        position: fixed;
        top: 20px;
        right: 20px;
        z-index: 100000;
        background: rgba(30, 30, 35, 0.95);
        backdrop-filter: blur(10px);
        -webkit-backdrop-filter: blur(10px);
        color: #fff;
        padding: 14px 20px;
        border-radius: 12px;
        box-shadow: 0 10px 30px rgba(0,0,0,0.35);
        border: 1px solid rgba(255,255,255,0.15);
        font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
        min-width: 280px;
        max-width: 340px;
        transition: all 0.3s cubic-bezier(0.25, 0.8, 0.25, 1);
        transform: translateY(-20px);
        opacity: 0;
      `;
      document.body.appendChild($progressCard);
      // 触发动画
      setTimeout(() => {
        if ($progressCard) {
          $progressCard.style.transform = "translateY(0)";
          $progressCard.style.opacity = "1";
        }
      }, 50);
    }
    
    $progressCard.innerHTML = `
      <div style="font-weight: 600; font-size: 14px; margin-bottom: 6px; display: flex; align-items: center; gap: 8px;">
        <span class="wx-spin-loader" style="display: inline-block; width: 14px; height: 14px; border: 2px solid #07C160; border-top-color: transparent; border-radius: 50%; animation: wx-spin 1s linear infinite; flex-shrink: 0;"></span>
        <span>${title}</span>
      </div>
      <div style="font-size: 12px; color: #ccc; line-height: 1.4; word-break: break-all;">${text}</div>
    `;
    
    // 添加 CSS 旋转动画
    if (!document.getElementById("wx-progress-style")) {
      const style = document.createElement("style");
      style.id = "wx-progress-style";
      style.textContent = `
        @keyframes wx-spin {
          0% { transform: rotate(0deg); }
          100% { transform: rotate(360deg); }
        }
      `;
      document.head.appendChild(style);
    }
  }

  function hideProgressCard(finalTitle, finalText, duration = 3000) {
    if (!$progressCard) return;
    
    const isErrorOrCancel = finalTitle.includes("取消") || finalTitle.includes("失败");
    const iconColor = isErrorOrCancel ? "#ff4d4f" : "#07C160";
    const icon = isErrorOrCancel ? "✗" : "✓";
    
    $progressCard.innerHTML = `
      <div style="font-weight: 600; font-size: 14px; margin-bottom: 6px; display: flex; align-items: center; gap: 8px;">
        <span style="color: ${iconColor}; font-weight: bold; flex-shrink: 0;">${icon}</span>
        <span>${finalTitle}</span>
      </div>
      <div style="font-size: 12px; color: #ccc; word-break: break-all;">${finalText}</div>
    `;
    
    setTimeout(() => {
      if ($progressCard) {
        $progressCard.style.transform = "translateY(-20px)";
        $progressCard.style.opacity = "0";
        setTimeout(() => {
          if ($progressCard) {
            __wx_remove_node($progressCard);
            $progressCard = null;
          }
        }, 300);
      }
    }, duration);
  }

  /**
   * 获取当前页 username
   */
  function __wx_get_username() {
    var ru = __wx_get_route_username();
    if (ru) return ru;
    var app = __wx_get_vue_app();
    var pinia = app && app.config && app.config.globalProperties && app.config.globalProperties.$pinia;
    var stores = pinia && pinia._s;
    if (stores && typeof stores.get === "function") {
      var candidates = ["profile", "userPage", "author", "finderProfile", "user"];
      for (var i = 0; i < candidates.length; i++) {
        var st = stores.get(candidates[i]);
        if (!st) continue;
        var u = (st.contact && st.contact.username) || (st.author && st.author.username) || st.username;
        if (u) return u;
      }
    }
    if (lastWechatProfileUsername) return lastWechatProfileUsername;
    return null;
  }

  /**
   * 加载一页 feeds（返回格式化后的 feeds + 原始 objects 用于同步）
   * @param {string} username
   * @param {string} lastBuffer
   * @returns {Promise<{feeds: Array, rawObjects: Array, lastBuffer: string, hasMore: boolean} | null>}
   */
  async function __wx_load_one_page(username, lastBuffer) {
    if (!my_username && typeof __wx_username !== "undefined" && __wx_username) {
      my_username = __wx_username;
    }
    if (!my_username) {
      var app = __wx_get_vue_app();
      var pinia = app && app.config && app.config.globalProperties && app.config.globalProperties.$pinia;
      var meStore = pinia && pinia._s && typeof pinia._s.get === "function" && pinia._s.get("me");
      if (meStore && meStore.finderUsername) {
        my_username = meStore.finderUsername;
      }
    }
    var payload = {
      username: username,
      finderUsername: my_username || username,
      lastBuffer: lastBuffer,
      needFansCount: 0,
      objectId: "0",
    };
    var r;
    if (typeof window !== "undefined") {
      window.__wx_internal_user_page_calls__ = (window.__wx_internal_user_page_calls__ || 0) + 1;
    }
    try {
      r = await WXU.API.finderUserPage(payload);
    } finally {
      if (typeof window !== "undefined") {
        window.__wx_internal_user_page_calls__ = Math.max(0, (window.__wx_internal_user_page_calls__ || 1) - 1);
      }
    }
    if (r.errCode !== 0) {
      WXU.error({ msg: r.errMsg, alert: 0 });
      return null;
    }
    const rawObjects = r.data.object || [];
    const feeds = rawObjects
      .map((obj) => WXU.format_feed(obj))
      .filter((feed) => feed && feed.type !== "live");
    const hasMore = !!(r.data.lastBuffer && rawObjects.length >= 15);
    return { feeds, rawObjects, lastBuffer: r.data.lastBuffer || "", hasMore };
  }

  function __wx_esc_html(s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  }

  function __wx_fmt_dur(ms) {
    var sec = Math.floor(Number(ms || 0) / 1000);
    if (!sec || sec <= 0) return "";
    var m = Math.floor(sec / 60);
    var s = sec % 60;
    return m + ":" + String(s).padStart(2, "0");
  }

  function __wx_build_queue_item(feed, quality) {
    var specs = Array.isArray(feed.spec) ? feed.spec : [];
    var h265 = "";
    var h264 = "";
    if (feed.url && specs.length) {
      var pick = function (cf) {
        var cands = specs.filter((s) => s && s.fileFormat && (cf == null || s.codingFormat === cf));
        if (!cands.length) return "";
        cands.sort((a, b) => ((b.levelOrder || 0) - (a.levelOrder || 0)) || ((b.videoBitrate || b.bitrate || 0) - (a.videoBitrate || a.bitrate || 0)));
        var sep = feed.url.indexOf("?") >= 0 ? "&" : "?";
        return feed.url + sep + "X-snsvideoflag=" + cands[0].fileFormat;
      };
      h265 = pick(2) || pick(null) || feed.url;
      h264 = pick(1) || pick(null) || feed.url;
    }
    var contact = feed.contact || {};
    var w = feed.width || (specs[0] && specs[0].width) || 0;
    var h = feed.height || (specs[0] && specs[0].height) || 0;
    var isPic = feed.type === "picture";
    var files = isPic && Array.isArray(feed.files)
      ? feed.files.map((f) => (typeof f === "string" ? f : (f && f.url ? (f.url + (f.urlToken || "")) : ""))).filter(Boolean)
      : undefined;
    return {
      work_id: String(feed.id || ""),
      url: feed.url || "",
      video_url: feed.url || "",
      video_url_h264: h264 || feed.url || "",
      video_url_h265: h265 || feed.url || "",
      description: feed.title || feed.description || "",
      createtime: String(feed.createtime || 0),
      key: String(feed.key || ""),
      author: contact.nickname || contact.id || "",
      type: isPic ? "picture" : "",
      files: files,
      bgm_url: (feed.bgm && feed.bgm.url) || "",
      cover_url: feed.cover_url || "",
      duration: Number(feed.duration || 0),
      resolution: w > 0 && h > 0 ? (w + "x" + h) : "",
      quality: quality || "default",
    };
  }

  /**
   * 打开批量下载弹窗（支持封面预览、精确已下载标注、画质选择、链接导出与入后台并发队列）
   */
  function __wx_open_batch_panel() {
    if (!WXU.API.finderUserPage) {
      WXU.error({ msg: "API 未完成初始化" });
      return;
    }
    const username = __wx_get_username();
    if (!username) {
      WXU.error({ msg: "username 不能为空" });
      return;
    }
    resetAuthorCacheIfNeeded(username);

    let allFeeds = [];
    let selectedSet = new Set();
    let downloadedIdSet = new Set();
    let activeFilter = "all";
    let nextMarker = pageLastBuffer;
    let hasMore = true;
    let isLoadingMore = false;
    let isCancelled = false;

    const $overlay = document.createElement("div");
    $overlay.style.cssText =
      "position:fixed;top:0;left:0;right:0;bottom:0;z-index:99999;background:rgba(0,0,0,0.62);display:flex;align-items:center;justify-content:center;";

    $overlay.innerHTML = `
      <div style="background:var(--popup-bg-color, #fff);color:var(--weui-FG-0,#1d1d1f);border-radius:14px;width:540px;max-width:92vw;max-height:84vh;display:flex;flex-direction:column;box-shadow:0 12px 40px rgba(0,0,0,0.35);overflow:hidden;">
        <div style="padding:14px 18px;border-bottom:1px solid rgba(0,0,0,0.08);display:flex;justify-content:space-between;align-items:center;">
          <div style="font-size:15px;font-weight:600;">批量下载 · 后端并发队列</div>
          <div style="font-size:12px;color:#888;" id="wx-dl-count">加载中...</div>
        </div>
        <div style="padding:8px 16px;display:flex;gap:6px;border-bottom:1px solid rgba(0,0,0,0.06);flex-wrap:wrap;align-items:center;justify-content:space-between;">
          <div style="display:flex;gap:4px;flex-wrap:wrap;">
            <button id="wx-dl-selall" class="button weui-btn weui-btn_default weui-btn_mini" style="font-size:12px;">全选</button>
            <button id="wx-dl-selnew" class="button weui-btn weui-btn_default weui-btn_mini" style="font-size:12px;">仅选未下载</button>
            <button id="wx-dl-selnone" class="button weui-btn weui-btn_default weui-btn_mini" style="font-size:12px;">全不选</button>
            <button id="wx-dl-selinv" class="button weui-btn weui-btn_default weui-btn_mini" style="font-size:12px;">反选</button>
          </div>
          <div style="display:flex;gap:4px;align-items:center;">
            <select id="wx-dl-type" style="font-size:12px;padding:3px 6px;border-radius:6px;border:1px solid rgba(0,0,0,0.15);">
              <option value="all">全部类型</option>
              <option value="media">视频</option>
              <option value="picture">图文</option>
            </select>
            <select id="wx-dl-quality" style="font-size:12px;padding:3px 6px;border-radius:6px;border:1px solid rgba(0,0,0,0.15);">
              <option value="default">默认画质</option>
              <option value="raw">原始原画</option>
              <option value="h265">H265</option>
              <option value="h264">H264</option>
            </select>
          </div>
        </div>
        <div id="wx-dl-list" style="flex:1;overflow-y:auto;min-height:200px;max-height:52vh;">
          <div style="text-align:center;padding:30px;color:#888;font-size:13px;">正在加载作品列表...</div>
        </div>
        <div style="padding:10px 16px;border-top:1px solid rgba(0,0,0,0.08);display:flex;justify-content:space-between;gap:6px;flex-wrap:wrap;align-items:center;">
          <div style="display:flex;gap:6px;">
            <button id="wx-dl-all" class="button weui-btn weui-btn_primary weui-btn_mini" style="font-size:12px;">全部加入队列</button>
            <button id="wx-dl-export" class="button weui-btn weui-btn_default weui-btn_mini" style="font-size:12px;">复制直链</button>
          </div>
          <div style="display:flex;gap:6px;">
            <button id="wx-dl-cancel" class="button weui-btn weui-btn_default weui-btn_mini" style="font-size:13px;">关闭</button>
            <button id="wx-dl-confirm" class="button weui-btn weui-btn_primary weui-btn_mini" style="font-size:13px;" disabled>加入队列</button>
          </div>
        </div>
      </div>
    `;

    document.body.appendChild($overlay);

    const $list = $overlay.querySelector("#wx-dl-list");
    const $count = $overlay.querySelector("#wx-dl-count");
    const $confirmBtn = $overlay.querySelector("#wx-dl-confirm");
    const $qualitySel = $overlay.querySelector("#wx-dl-quality");
    const $typeSel = $overlay.querySelector("#wx-dl-type");
    const $loadMoreBtn = document.createElement("div");

    function getVisibleIndices() {
      const out = [];
      allFeeds.forEach((f, i) => {
        if (activeFilter === "all" || f.type === activeFilter) out.push(i);
      });
      return out;
    }

    function updateCount() {
      $count.textContent = `已选 ${selectedSet.size}/${allFeeds.length}`;
      $confirmBtn.textContent = `加入队列 (${selectedSet.size})`;
      $confirmBtn.disabled = selectedSet.size === 0;
    }

    function renderItem(feed, idx) {
      const title = feed.title || feed.description || "无标题";
      const safeTitle = __wx_esc_html(title.length > 46 ? title.slice(0, 46) + "…" : title);
      const checked = selectedSet.has(idx) ? "checked" : "";
      const isDone = downloadedIdSet.has(String(feed.id || ""));
      const dur = __wx_fmt_dur(feed.duration);
      const kindBadge = feed.type === "picture"
        ? '<span style="font-size:10px;padding:1px 5px;border-radius:4px;background:rgba(49,130,206,0.14);color:#3182ce;">图文</span>'
        : '<span style="font-size:10px;padding:1px 5px;border-radius:4px;background:rgba(7,193,96,0.12);color:#07C160;">视频</span>';
      const doneBadge = isDone
        ? '<span style="font-size:10px;padding:1px 5px;border-radius:4px;background:rgba(7,193,96,0.18);color:#07C160;font-weight:600;">已下载</span>'
        : "";
      const thumb = feed.cover_url
        ? `<img src="${__wx_esc_html(feed.cover_url)}" style="width:44px;height:30px;object-fit:cover;border-radius:4px;flex-shrink:0;background:#eee;">`
        : "";
      return `<div style="display:flex;align-items:center;gap:8px;padding:7px 14px;border-bottom:1px solid rgba(0,0,0,0.05);cursor:pointer;" data-idx="${idx}">
        <input type="checkbox" ${checked} style="width:16px;height:16px;cursor:pointer;flex-shrink:0;">
        ${thumb}
        <div style="flex:1;min-width:0;">
          <div style="font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${__wx_esc_html(title)}">${safeTitle}</div>
          <div style="display:flex;gap:6px;align-items:center;margin-top:2px;font-size:11px;color:#888;">
            ${kindBadge}
            ${dur ? `<span>⏱ ${dur}</span>` : ""}
            ${doneBadge}
          </div>
        </div>
      </div>`;
    }

    function rerenderList() {
      $list.innerHTML = "";
      const indices = getVisibleIndices();
      if (indices.length === 0 && !hasMore) {
        $list.innerHTML = '<div style="text-align:center;padding:30px;color:#888;font-size:13px;">没有符合条件的作品</div>';
        return;
      }
      indices.forEach((idx) => {
        const div = document.createElement("div");
        div.innerHTML = renderItem(allFeeds[idx], idx);
        $list.appendChild(div.firstChild);
      });
      $loadMoreBtn.innerHTML = hasMore
        ? '<div style="text-align:center;padding:12px;cursor:pointer;color:var(--weui-LINK,#576b95);font-size:13px;font-weight:500;">⬇ 加载更多作品...</div>'
        : '<div style="text-align:center;padding:12px;color:#888;font-size:13px;">没有更多了</div>';
      $list.appendChild($loadMoreBtn);
    }

    function appendFeeds(feeds, startIdx) {
      if ($loadMoreBtn.parentNode) __wx_remove_node($loadMoreBtn);
      feeds.forEach((feed, i) => {
        if (activeFilter !== "all" && feed.type !== activeFilter) return;
        const idx = startIdx + i;
        const div = document.createElement("div");
        div.innerHTML = renderItem(feed, idx);
        $list.appendChild(div.firstChild);
      });
      $loadMoreBtn.innerHTML = hasMore
        ? '<div style="text-align:center;padding:12px;cursor:pointer;color:var(--weui-LINK,#576b95);font-size:13px;font-weight:500;">⬇ 加载更多作品...</div>'
        : '<div style="text-align:center;padding:12px;color:#888;font-size:13px;">没有更多了</div>';
      $list.appendChild($loadMoreBtn);
    }

    // 拉取已下载 ID 用于去重标注
    WXU.request({ method: "GET", url: "/__wx_channels_api/downloaded-ids" })
      .then((res) => {
        const data = res && res[1];
        if (data && Array.isArray(data.ids)) {
          downloadedIdSet = new Set(data.ids.map(String));
          if (allFeeds.length > 0) rerenderList();
        }
      })
      .catch(() => {});

    // 加载更多
    async function loadMore() {
      if (isLoadingMore || !hasMore || isCancelled) return;
      isLoadingMore = true;
      $loadMoreBtn.innerHTML = `<div style="text-align:center;padding:12px;color:#888;font-size:13px;">加载中...</div>`;
      try {
        const page = await __wx_load_one_page(username, nextMarker);
        if (!page || isCancelled) return;
        const startIdx = allFeeds.length;
        allFeeds.push(...page.feeds);
        page.feeds.forEach((f, i) => {
          if (!downloadedIdSet.has(String(f.id || ""))) {
            selectedSet.add(startIdx + i);
          }
        });
        nextMarker = page.lastBuffer;
        hasMore = page.hasMore;
        appendFeeds(page.feeds, startIdx);
        updateCount();
      } catch (ex) {
        $loadMoreBtn.innerHTML = `<div style="text-align:center;padding:12px;color:#f00;font-size:13px;">加载失败，点击重试</div>`;
      } finally {
        isLoadingMore = false;
      }
    }

    $loadMoreBtn.addEventListener("click", loadMore);
    $typeSel.onchange = () => {
      activeFilter = $typeSel.value || "all";
      rerenderList();
    };

    $list.addEventListener("scroll", () => {
      if ($list.scrollHeight - $list.scrollTop - $list.clientHeight < 40) {
        loadMore();
      }
    });

    function close() {
      isCancelled = true;
      __wx_remove_node($overlay);
    }

    $list.addEventListener("click", (e) => {
      if ($loadMoreBtn.contains(e.target)) return;
      const row = e.target.closest("[data-idx]");
      if (!row) return;
      const idx = parseInt(row.dataset.idx, 10);
      const cb = row.querySelector("input[type=checkbox]");
      if (e.target === cb) {
        if (cb.checked) selectedSet.add(idx);
        else selectedSet.delete(idx);
      } else {
        if (selectedSet.has(idx)) {
          selectedSet.delete(idx);
          cb.checked = false;
        } else {
          selectedSet.add(idx);
          cb.checked = true;
        }
      }
      updateCount();
    });

    $overlay.querySelector("#wx-dl-selall").onclick = () => {
      getVisibleIndices().forEach((i) => selectedSet.add(i));
      $list.querySelectorAll("[data-idx] input[type=checkbox]").forEach((cb) => (cb.checked = true));
      updateCount();
    };
    $overlay.querySelector("#wx-dl-selnew").onclick = () => {
      selectedSet.clear();
      getVisibleIndices().forEach((i) => {
        if (!downloadedIdSet.has(String(allFeeds[i].id || ""))) {
          selectedSet.add(i);
        }
      });
      $list.querySelectorAll("[data-idx]").forEach((row) => {
        const idx = parseInt(row.dataset.idx, 10);
        const cb = row.querySelector("input[type=checkbox]");
        if (cb) cb.checked = selectedSet.has(idx);
      });
      updateCount();
    };
    $overlay.querySelector("#wx-dl-selnone").onclick = () => {
      selectedSet.clear();
      $list.querySelectorAll("[data-idx] input[type=checkbox]").forEach((cb) => (cb.checked = false));
      updateCount();
    };
    $overlay.querySelector("#wx-dl-selinv").onclick = () => {
      getVisibleIndices().forEach((i) => {
        if (selectedSet.has(i)) selectedSet.delete(i);
        else selectedSet.add(i);
      });
      $list.querySelectorAll("[data-idx]").forEach((row) => {
        const idx = parseInt(row.dataset.idx, 10);
        const cb = row.querySelector("input[type=checkbox]");
        if (cb) cb.checked = selectedSet.has(idx);
      });
      updateCount();
    };

    $overlay.querySelector("#wx-dl-export").onclick = async () => {
      const target = allFeeds.filter((_, i) => selectedSet.has(i));
      const list = target.length ? target : allFeeds;
      const lines = list.map((f) => f.url || "").filter(Boolean).join("\n");
      if (!lines) {
        WXU.toast("暂无可复制的视频链接");
        return;
      }
      try {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          await navigator.clipboard.writeText(lines);
        }
        WXU.toast(`已复制 ${list.length} 条作品直链`);
      } catch (_) {
        WXU.toast("复制失败，请检查剪贴板权限");
      }
    };

    $overlay.querySelector("#wx-dl-cancel").onclick = close;

    // 提交到后端持久化并发队列（含完整元数据与去重）
    async function doBatchDownload(feeds) {
      const quality = ($qualitySel && $qualitySel.value) || "default";
      close();
      const queueItems = feeds.map((f) => __wx_build_queue_item(f, quality));
      showProgressCard("提交下载队列", `正在加入 ${queueItems.length} 个作品到后台队列...`);
      try {
        var [qErr, qRes] = await WXU.request({
          method: "POST",
          url: "/__wx_channels_api/queue-enqueue",
          body: { items: queueItems, force: false },
        });
        if (!qErr && qRes) {
          hideProgressCard(
            "已加入后台下载队列",
            `新增 ${qRes.added || 0} 个任务（跳过重复 ${qRes.dedup_skipped || 0} 个），可在主界面「采集与队列」查看实时进度`,
          );
          return;
        }
      } catch (_) {}

      // 兜底：逐条调用同步下载接口
      let completed = 0;
      let failed = 0;
      for (let i = 0; i < queueItems.length; i++) {
        const it = queueItems[i];
        showProgressCard("批量下载中", `[${i + 1}/${queueItems.length}] ${__wx_esc_html((it.description || "作品").slice(0, 18))}`);
        try {
          var [err] = await WXU.request({
            method: "POST",
            url: "/__wx_channels_api/download",
            body: it,
          });
          if (err) failed++;
          else completed++;
        } catch (_) {
          failed++;
        }
      }
      hideProgressCard("批量下载完成", `成功 ${completed}，失败 ${failed}`);
    }

    $overlay.querySelector("#wx-dl-confirm").onclick = async () => {
      const selected = allFeeds.filter((_, i) => selectedSet.has(i));
      if (selected.length === 0) {
        WXU.toast("未选择任何作品");
        return;
      }
      await doBatchDownload(selected);
    };

    $overlay.querySelector("#wx-dl-all").onclick = async () => {
      const $allBtn = $overlay.querySelector("#wx-dl-all");
      $allBtn.disabled = true;
      $allBtn.textContent = "正在加载所有作品...";

      while (hasMore && !isCancelled) {
        const page = await __wx_load_one_page(username, nextMarker);
        if (!page || isCancelled) break;
        const startIdx = allFeeds.length;
        allFeeds.push(...page.feeds);
        page.feeds.forEach((f, i) => {
          if (!downloadedIdSet.has(String(f.id || ""))) selectedSet.add(startIdx + i);
        });
        appendFeeds(page.feeds, startIdx);
        nextMarker = page.lastBuffer;
        hasMore = page.hasMore;
        updateCount();
      }

      if (isCancelled) return;
      if (allFeeds.length === 0) {
        WXU.toast("没有找到可下载的作品");
        return;
      }
      await doBatchDownload(allFeeds);
    };

    (() => {
      if (cachedFeeds.length > 0) {
        $list.innerHTML = "";
        allFeeds.push(...cachedFeeds);
        cachedFeeds.forEach((f, i) => {
          if (!downloadedIdSet.has(String(f.id || ""))) selectedSet.add(i);
        });
        appendFeeds(cachedFeeds, 0);
        updateCount();
      } else {
        (async () => {
          try {
            const page = await __wx_load_one_page(username, "");
            if (!page || isCancelled) {
              if (!isCancelled) {
                $list.innerHTML = '<div style="text-align:center;padding:30px;color:#f00;font-size:13px;">加载失败</div>';
              }
              return;
            }
            $list.innerHTML = "";
            allFeeds.push(...page.feeds);
            page.feeds.forEach((f, i) => {
              if (!downloadedIdSet.has(String(f.id || ""))) selectedSet.add(i);
            });
            nextMarker = page.lastBuffer;
            hasMore = page.hasMore;
            appendFeeds(page.feeds, 0);
            updateCount();

            if (allFeeds.length === 0) {
              $list.innerHTML = '<div style="text-align:center;padding:30px;color:#888;font-size:13px;">没有找到作品</div>';
            }
          } catch (ex) {
            if (!isCancelled) {
              $list.innerHTML = `<div style="text-align:center;padding:30px;color:#f00;font-size:13px;">加载失败: ${ex.message || ex}</div>`;
            }
          }
        })();
      }
    })();
  }

  /**
   * 同步作者作品到工具后端（使用 ProgressCard 进度，可取消）
   */
  async function __wx_sync_author($syncBtn) {
    if (!WXU.API.finderUserPage) {
      WXU.error({ msg: "API 未完成初始化" });
      return;
    }
    const username = __wx_get_username();
    if (!username) {
      WXU.error({ msg: "username 不能为空" });
      return;
    }
    resetAuthorCacheIfNeeded(username);

    let cancelled = false;
    let totalSynced = 0;
    let pageNum = 0;

    // 按钮变为取消态
    const origText = $syncBtn.innerText;
    const origOnclick = $syncBtn.onclick;
    $syncBtn.innerText = "取消同步";
    $syncBtn.onclick = () => {
      cancelled = true;
      $syncBtn.innerText = "取消中...";
      $syncBtn.disabled = true;
    };

    showProgressCard("同步作者作品中", "正在开始同步...");

    const restore = () => {
      $syncBtn.innerText = origText;
      $syncBtn.onclick = origOnclick;
      $syncBtn.disabled = false;
    };

    try {
      // 1. 同步已经在页面上缓存的原始 rawObjects
      if (cachedRawObjects.length > 0) {
        var rawVideoObjects = cachedRawObjects.filter((obj) => {
          if (!obj.objectDesc) return false;
          return obj.objectDesc.mediaType === 4 || obj.objectDesc.mediaType === 2;
        });
        if (rawVideoObjects.length > 0) {
          await WXU.request({
            method: "POST",
            url: "/__wx_channels_api/sync-feed",
            body: { username, feeds: rawVideoObjects },
          });
        }
        totalSynced += rawVideoObjects.length;
        showProgressCard("同步作者作品中", `已同步页面已加载的 ${totalSynced} 个作品...`);
      }

      // 2. 然后继续加载剩余页
      let nextMarker = pageLastBuffer;
      let hasMore = true;
      
      // 如果没有已缓存的数据，说明还没加载，从头开始
      if (cachedFeeds.length === 0) {
        nextMarker = "";
      }

      while (hasMore && !cancelled) {
        pageNum++;
        showProgressCard(
          "同步作者作品中", 
          `正在加载第 ${pageNum} 页数据...<br>已同步 ${totalSynced} 个作品`
        );
        
        const page = await __wx_load_one_page(username, nextMarker);
        if (!page || cancelled) break;

        if (page.feeds.length > 0) {
          var rawVideoObjects = page.rawObjects.filter((obj) => {
            if (!obj.objectDesc) return false;
            return obj.objectDesc.mediaType === 4 || obj.objectDesc.mediaType === 2;
          });
          if (rawVideoObjects.length > 0) {
            await WXU.request({
              method: "POST",
              url: "/__wx_channels_api/sync-feed",
              body: { username, feeds: rawVideoObjects },
            });
          }
          totalSynced += rawVideoObjects.length;
        }

        nextMarker = page.lastBuffer;
        hasMore = page.hasMore;
      }

      if (cancelled) {
        hideProgressCard("同步已取消", `已同步 ${totalSynced} 个作品`);
      } else {
        hideProgressCard("同步完成", `共同步 ${totalSynced} 个作品`);
      }
    } catch (ex) {
      WXU.error({ msg: "同步失败: " + (ex.message || ex) });
      hideProgressCard("同步失败", ex.message || ex);
    } finally {
      restore();
    }
  }

  function __wx_remove_floating_bar() {
    if (fallbackTimer) {
      clearTimeout(fallbackTimer);
      fallbackTimer = null;
    }
    var bar = typeof document !== "undefined" ? document.getElementById("wx-profile-floating-bar") : null;
    if (bar) __wx_remove_node(bar);
  }

  function __wx_ensure_floating_bar() {
    if (typeof document === "undefined" || !document.body) return null;
    var existing = document.getElementById("wx-profile-floating-bar");
    if (existing) return existing;

    var $bar = document.createElement("div");
    $bar.id = "wx-profile-floating-bar";
    $bar.style.cssText =
      "position:fixed;right:20px;bottom:76px;z-index:100000;display:flex;gap:8px;align-items:center;" +
      "background:rgba(30,30,35,0.92);color:#fff;padding:8px 12px;border-radius:12px;" +
      "box-shadow:0 8px 24px rgba(0,0,0,0.35);border:1px solid rgba(255,255,255,0.12);" +
      "font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,sans-serif;";

    var $syncBtn = document.createElement("button");
    $syncBtn.id = "wx-profile-float-sync";
    $syncBtn.className = "button h-7 weui-btn weui-btn_primary weui-btn_mini";
    $syncBtn.style.cssText =
      "border:0;border-radius:14px;padding:6px 12px;background:#07C160;color:#fff;font-size:12px;font-weight:600;cursor:pointer;";
    $syncBtn.innerText = "同步当前作者作品";
    $syncBtn.onclick = () => __wx_sync_author($syncBtn);

    var $batchBtn = document.createElement("button");
    $batchBtn.id = "wx-profile-float-batch";
    $batchBtn.className = "button h-7 weui-btn weui-btn_default weui-btn_mini";
    $batchBtn.style.cssText =
      "border:1px solid rgba(255,255,255,0.2);border-radius:14px;padding:6px 12px;background:rgba(255,255,255,0.12);color:#fff;font-size:12px;cursor:pointer;";
    $batchBtn.innerText = "批量下载";
    $batchBtn.onclick = () => __wx_open_batch_panel();

    $bar.appendChild($syncBtn);
    $bar.appendChild($batchBtn);
    document.body.appendChild($bar);
    return $bar;
  }

  /**
   * 插入操作按钮
   */
  function __wx_insert_buttons($targetOperation) {
    const $operation = $targetOperation || __wx_find_opr_area();
    if (!$operation) return false;
    __wx_remove_floating_bar();
    if ($operation.querySelector("#wx-sync-author-btn")) return true;

    // 创建按钮容器，保证两个按钮紧挨着
    const $wrap = document.createElement("span");
    $wrap.id = "wx-profile-btn-wrap";
    $wrap.style.cssText = "display:inline-flex;gap:4px;margin-left:8px;";

    // --- 批量下载按钮 ---
    const $btn = document.createElement("button");
    $btn.id = "wx-batch-download-btn";
    $btn.className = "button h-7 weui-btn weui-btn_default weui-btn_mini";
    $btn.innerText = "批量下载";
    $btn.onclick = () => __wx_open_batch_panel();

    // --- 同步作者作品按钮 ---
    const $syncBtn = document.createElement("button");
    $syncBtn.id = "wx-sync-author-btn";
    $syncBtn.className = "button h-7 weui-btn weui-btn_default weui-btn_mini";
    $syncBtn.innerText = "同步作品";
    $syncBtn.title = "同步当前作者作品到系统";
    $syncBtn.onclick = () => __wx_sync_author($syncBtn);

    $wrap.appendChild($btn);
    $wrap.appendChild($syncBtn);
    $operation.appendChild($wrap);

    return true;
  }

  function __wx_reconcile_profile_ui() {
    var routeUsername = __wx_get_route_username();
    if (routeUsername) {
      resetAuthorCacheIfNeeded(routeUsername);
    }
    var $operation = __wx_find_opr_area();
    if ($operation) {
      __wx_insert_buttons($operation);
      return;
    }
    if (__wx_is_profile_route()) {
      if (
        typeof document !== "undefined" &&
        !document.getElementById("wx-profile-floating-bar") &&
        !fallbackTimer
      ) {
        fallbackTimer = setTimeout(() => {
          fallbackTimer = null;
          if (!__wx_find_opr_area() && __wx_is_profile_route()) {
            __wx_ensure_floating_bar();
          }
        }, 800);
      }
    } else {
      __wx_remove_floating_bar();
    }
  }

  function __wx_schedule_mount() {
    if (mountDebounceTimer) return;
    mountDebounceTimer = setTimeout(() => {
      mountDebounceTimer = null;
      __wx_reconcile_profile_ui();
    }, 60);
  }

  WXU.onInit((data) => {
    my_username = (data && data.mainFinderUsername) || my_username;
  });

  if (typeof window !== "undefined" && typeof window.addEventListener === "function") {
    window.addEventListener("wx-liteapp-route-change", () => __wx_reconcile_profile_ui());
    window.addEventListener("hashchange", () => __wx_reconcile_profile_ui());
    window.addEventListener("popstate", () => __wx_reconcile_profile_ui());
  }

  function __wx_start_profile_observer() {
    if (typeof document === "undefined" || typeof MutationObserver === "undefined") return false;
    var $root = document.getElementById("app") || document.body || document.documentElement;
    if (!$root) return false;
    var obs = new MutationObserver(() => {
      var $op = __wx_find_opr_area();
      if ($op && $op.querySelector("#wx-sync-author-btn")) {
        if (document.getElementById("wx-profile-floating-bar")) {
          __wx_remove_floating_bar();
        }
        return;
      }
      __wx_schedule_mount();
    });
    obs.observe($root, { childList: true, subtree: true });
    __wx_reconcile_profile_ui();
    return true;
  }

  if (!__wx_start_profile_observer()) {
    WXU.onDOMContentLoaded(__wx_start_profile_observer);
  }
})();
