/* Shared, side-effect-free share text extraction. Keep desktop_clipboard.py in parity. */
const DownloadLinks = {
    biliItem(value) {
        let url; try {url=new URL(value);} catch(_){return null;}
        const match=url.pathname.match(/\/(BV[A-Za-z0-9]{10}|av\d+)/i);
        if(!match)return null;
        const bvid=match[1].slice(0,2).toLowerCase()==='bv'?'BV'+match[1].slice(2):match[1].toLowerCase();
        const page=Math.max(1,Math.min(10000,parseInt(url.searchParams.get('p'),10)||1));
        return {bvid,page_num:page,title:bvid};
    },
    platform(value) {
        let u;
        try { u = new URL(value); } catch (_) { return null; }
        if (!['http:', 'https:'].includes(u.protocol) || u.username || u.password || (u.port && !['80', '443'].includes(u.port))) return null;
        const h = u.hostname.toLowerCase(), p = u.pathname;
        if ((['v.douyin.com','live.douyin.com'].includes(h) && p.replace(/\//g,'')) || (['douyin.com','www.douyin.com','www.iesdouyin.com','iesdouyin.com'].includes(h) && /^\/(video|note|user|mix|music|vsdetail|episode|share)\//.test(p))) return 'douyin';
        if ((['v.kuaishou.com','v.gifshow.com'].includes(h) && p.replace(/\//g,'')) || (['kuaishou.com','www.kuaishou.com'].includes(h) && /^\/(short-video|f|s)\//.test(p))) return 'kuaishou';
        if (['xhslink.com', 'www.xhslink.com'].includes(h) || (['xiaohongshu.com', 'www.xiaohongshu.com'].includes(h) && /^\/(explore|discovery\/item)\//.test(p))) return 'xhs';
        if ((['b23.tv','www.b23.tv'].includes(h)&&p.replace(/\//g,'')) || (h==='space.bilibili.com'&&/^\/\d+/.test(p)) || (['bilibili.com','www.bilibili.com','m.bilibili.com'].includes(h)&&/^\/(video\/(BV[A-Za-z0-9]{10}|av\d+)|bangumi\/(play|media)\/|medialist\/|list\/)/i.test(p))) return 'bili';
        if (h === 'mp.weixin.qq.com' && (p === '/s' || p.startsWith('/s/'))) return 'wechat';
        if (['weixin.qq.com', 'www.weixin.qq.com', 'channels.weixin.qq.com'].includes(h) && /^\/(sph\/|mobile\/sf\/|web\/pages\/feed|finder\/)/.test(p)) return 'channels';
        return null;
    },
    extract(text) {
        if (typeof text !== 'string' || text.length > 65536) return [];
        const links = [], seen = new Set();
        for (const raw of text.match(/https?:\/\/[^\s<>"'，。；！？【】（）\u4e00-\u9fff]+/gi) || []) {
            const url = raw.replace(/[).,;!?\]}>:、…]+$/, '');
            const platform = this.platform(url);
            if (platform && !seen.has(url)) { links.push({platform, url}); seen.add(url); }
        }
        for (const m of text.matchAll(/(?:^|[^A-Za-z0-9/])(BV[A-Za-z0-9]{10}|av\d{1,16})(?![A-Za-z0-9])/gi)) {
            const id = m[1].slice(0, 2).toLowerCase() === 'bv' ? 'BV' + m[1].slice(2) : m[1].toLowerCase();
            if (!links.some(l => l.url.toLowerCase().includes(id.toLowerCase()))) links.push({platform:'bili', url:'https://www.bilibili.com/video/' + id});
        }
        return links.slice(0, 100);
    }
};
if (typeof module !== 'undefined') module.exports = DownloadLinks;
