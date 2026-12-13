// Browser-free regression tests run the actual controller and parser methods.
const assert=require('node:assert/strict'), fs=require('node:fs'), vm=require('node:vm');
const links=require('../frontend/js/utils/download_links.js');
assert.deepEqual(links.biliItem('https://www.bilibili.com/video/bv1234567890?p=2'),{bvid:'BV1234567890',page_num:2,title:'BV1234567890'});
assert.equal(links.biliItem('https://b23.tv/example'),null);
const deferred=()=>{let resolve;const promise=new Promise(r=>resolve=r);return {promise,resolve};};
const fake=()=>({value:'',checked:false,disabled:false,textContent:'',innerHTML:'',style:{},replaceChildren(){},append(){},querySelector(){return fake();}});
function environment(){
    const nodes=new Map(),storage=new Map(),controls=[fake(),fake(),fake()],folderControls=[fake(),fake(),fake()];
    const document={visibilityState:'visible',hasFocus:()=>true,getElementById:id=>nodes.get(id),querySelectorAll:selector=>selector.includes('lw-use-folders')?folderControls:controls,createElement:fake};
    const context=vm.createContext({console,URL,Map,Set,Promise,Date,Number,String,JSON,Math,document,window:{},navigator:{},localStorage:{getItem:k=>storage.get(k)||null,setItem:(k,v)=>storage.set(k,v),removeItem:k=>storage.delete(k)},setTimeout,clearTimeout,DownloadLinks:links,Toast:{info(){},error(){},success(){},show(){}},API:{settings:{}},Router:{currentKey:'xhs_download'},Modal:{},App:{}});
    vm.runInContext(fs.readFileSync('frontend/js/components/link_workspace.js','utf8'),context);
    return {context,nodes,storage,controls,folderControls,work:vm.runInContext('LinkWorkspace',context)};
}
async function clipboardLifecycle(){
    const {context,work}=environment();let parses=0, snapshot={available:true,active:true,links:[{platform:'xhs',url:'https://xhslink.com/a'}]};
    context.window.pywebview={api:{read_download_links:async()=>snapshot}};
    const st={key:'xhs_download',cfg:{platform:'xhs',name:'小红书',batch:true,parse:async()=>{parses++;return true;}},input:fake(),root:{querySelector:()=>fake()},seen:'',autoText:'',notice:fake()};
    work.active=st;work.states.xhs_download=st;work.notice=(s,text,choices)=>{s.message=text;s.choices=choices;};
    await work.readClipboard(st,false);await Promise.resolve();
    assert.equal(st.input.value,'https://xhslink.com/a');assert.equal(parses,1);
    await work.readClipboard(st,false);assert.equal(parses,1,'same clipboard does not parse twice');
    st.input.value='正在编辑的草稿';snapshot={...snapshot,links:[{platform:'xhs',url:'https://xhslink.com/b'}]};
    await work.readClipboard(st,false);assert.equal(st.input.value,'正在编辑的草稿');assert.equal(parses,1);
    const pending=deferred();context.window.pywebview.api.read_download_links=()=>pending.promise;
    const running=work.readClipboard(st,false);work.leave();pending.resolve(snapshot);await running;
    assert.equal(st.input.value,'正在编辑的草稿','leaving prevents old clipboard injection');
    work.active=st;st.input.value='';st.task={running:true};work.offerLinks(st,snapshot.links);assert.equal(st.input.value,'','a running download keeps input unchanged');
}
async function preferenceRace(){
    const {work,context,controls}=environment();const old=deferred();context.API.settings.get=()=>old.promise;
    const reading=work.refreshPreferences();context.API.settings.save=async()=>({});
    await work.saveTextPreference(true,controls[0]);old.resolve({save_media_text:false});await reading;
    assert.ok(controls.every(c=>c.checked),'stale GET cannot undo a user opt-in across cached pages');
    work.preferencesChanged({save_media_text:false});assert.ok(controls.every(c=>!c.checked));
}
async function mediaPreferenceSynchronization(){
    const {work,context,controls,folderControls}=environment();
    const saved={save_media_text:false,media_use_folders:false}, writes=[];
    context.API.settings.get=async()=>({...saved});
    context.API.settings.save=async patch=>{writes.push({...patch});Object.assign(saved,patch);return {...saved};};
    await work.refreshPreferences();
    await Promise.all([work.saveTextPreference(true,controls[0]),work.savePreference('media_use_folders',true,folderControls[0])]);
    assert.equal(writes.length,2);assert.ok(saved.save_media_text&&saved.media_use_folders);
    assert.ok(controls.every(c=>c.checked)&&folderControls.every(c=>c.checked));
    await work.savePreference('media_use_folders',false,folderControls[1]);
    assert.ok(controls.every(c=>c.checked),'changing folders must not reset caption preference');
    assert.ok(folderControls.every(c=>!c.checked));
    const old=deferred();context.API.settings.get=()=>old.promise;
    const reading=work.refreshPreferences();await Promise.resolve();
    await work.savePreference('media_use_folders',true,folderControls[0]);
    old.resolve({save_media_text:false,media_use_folders:false});await reading;
    assert.ok(folderControls.every(c=>c.checked),'late GET cannot undo the new folder selection');
    work.preferencesChanged({save_media_text:false});
    assert.ok(folderControls.every(c=>c.checked),'partial settings updates preserve unrelated fields');
}
async function mediaPayloadAndSaveBarrier(){
    const {context,work}=environment();const gate=deferred(), requests=[];
    work.preferenceWrite=gate.promise;
    context.fetch=async(url,options)=>{requests.push({url,body:JSON.parse(options.body)});return {ok:true,status:200,text:async()=>'{"success":true}'};};
    vm.runInContext(fs.readFileSync('frontend/js/api.js','utf8'),context);const api=vm.runInContext('API',context);
    const request=api.channels.download('https://fixture.invalid/video','舞蹈训练',1794724200,null,{author:'作者',work_id:'post-1'});
    await Promise.resolve();assert.equal(requests.length,0,'download waits for persisted folder preference');
    gate.resolve();await request;
    assert.equal(requests[0].body.author,'作者');assert.equal(requests[0].body.work_id,'post-1');assert.equal(requests[0].body.createtime,1794724200);
}
async function mediaMetadataSurvivesPages(){
    const {context,work}=environment();let channelArgs,biliItems;
    work.begin=()=>true;work.end=()=>{};work.track=()=>{};
    context.API.channels={downloadAsync:async(...args)=>{channelArgs=args;return {success:true,task_id:'test'};}};
    vm.runInContext(fs.readFileSync('frontend/js/components/channels.js','utf8'),context);
    const page=vm.runInContext('ChannelsPage',context);page.currentVideoData={data:{authorInfo:{nickname:'视频号作者'},feedInfo:{id:'work-id'}}};
    await page.startDownloadFlow('https://fixture.invalid/video','舞蹈',1794724200,null);
    assert.equal(channelArgs[4].author,'视频号作者');assert.equal(channelArgs[4].work_id,'work-id');
    context.App.downloadChannelsVideo=(...args)=>{channelArgs=args;};
    vm.runInContext(fs.readFileSync('frontend/js/components/channels_user.js','utf8'),context);
    const user=vm.runInContext('ChannelsUserPage',context);user.authorInfo={nickname:'收藏作者'};
    user.submitSingleDownload({id:'saved-work',description:'舞蹈',createtime:1794724200},'https://fixture.invalid/video');
    assert.equal(channelArgs[5].author,'收藏作者');assert.equal(channelArgs[5].work_id,'saved-work');
    context.App.ensureFFmpeg=fn=>fn();context.Router.pageCache={bili_download:{el:{querySelectorAll:()=>[{dataset:{bvid:'BV1234567890',page:'2',title:'第二集',cid:'22',bangumi:'true',bangumiTitle:'节目',published:'1794724200'}}]}}};
    vm.runInContext(fs.readFileSync('frontend/js/components/bili/bili_download.js','utf8'),context);
    const bili=vm.runInContext('BiliDownloadPage',context);bili.chooseAndStart=items=>{biliItems=items;};
    await bili.downloadParsedSelection();assert.equal(biliItems[0].published,'1794724200');assert.equal(biliItems[0].page_num,2);
}
async function parserRaces(){
    const cases=[
        ['xhs/xhs_download.js','XhsDownloadPage','parsePreview','xhs_download','xhs-urls-input','btn-xhs-parse-preview','xhs-download-preview-container','xhs','parse'],
        ['bili/bili_download.js','BiliDownloadPage','parsePreview','bili_download','bili-urls-input','btn-bili-parse-preview','bili-download-preview-container','bili','detectUrl'],
        ['kuaishou/ks_parse.js','KsParsePage','parseUrl','ks_parse','ks-url-input','ks-parse-btn','ks-download-result','kuaishou','parseSingle'],
        ['channels.js','ChannelsPage','fetchProfile','channels','channels-url-input','btn-channels-parse','channels-result-container','channels','fetchVideoProfile']
    ];
    for(const [file,name,method,key,inputId,buttonId,resultId,api,apiMethod] of cases){
        const {context,work,nodes}=environment();context.Router.currentKey=key;
        const input=fake();input.value='https://xhslink.com/a';nodes.set(inputId,input);nodes.set(buttonId,fake());nodes.set(resultId,fake());
        nodes.set('channels-status-container',fake());nodes.set('channels-status-text',fake());nodes.set('channels-status-spinner',fake());
        const d=deferred();context.API[api]={[apiMethod]:()=>d.promise};
        vm.runInContext(fs.readFileSync('frontend/js/components/'+file,'utf8'),context);
        const page=vm.runInContext(name,context);const running=page[method]();
        // Same text and route, but a different route generation and DOM root.
        work.epoch++;const replacement=fake();replacement.value=input.value;nodes.set(inputId,replacement);
        d.resolve({type:'视频',title:'STALE',author:{nickname:'stale'},images:[],stats:{},pages:[],data:{feedInfo:{}}});
        await running;assert.equal(nodes.get(resultId).innerHTML,'',name+' rejects a detached input response');
    }
    // A → B → A where the oldest A resolves last must keep the newest A result.
    const {context,nodes}=environment();const input=fake();input.value='A';nodes.set('xhs-urls-input',input);nodes.set('btn-xhs-parse-preview',fake());const result=fake();nodes.set('xhs-download-preview-container',result);
    const calls=[];context.API.xhs={parse:()=>{const d=deferred();calls.push(d);return d.promise;}};
    vm.runInContext(fs.readFileSync('frontend/js/components/xhs/xhs_download.js','utf8'),context);const page=vm.runInContext('XhsDownloadPage',context);
    page._esc=v=>String(v||'');const a=page.parsePreview();input.value='B';const b=page.parsePreview();input.value='A';const last=page.parsePreview();
    const detail=title=>({type:'视频',title,author:{nickname:'author'},images:[]});
    calls[2].resolve(detail('LATEST'));await last;const html=result.innerHTML;assert.ok(html.includes('LATEST'));
    calls[0].resolve(detail('STALE'));calls[1].resolve(detail('STALE B'));await Promise.all([a,b]);assert.equal(result.innerHTML,html);
}
function workspaceGuardsAndHistory(){
    const {work,context}=environment();
    assert.equal(work.mediaPreferencePages.has('proxy'),false,'proxy page must not receive media preference bar');
    const cfgs=work.configs();
    assert.equal(cfgs.xhs_download.history,'/api/xhs/history?limit=100');
    assert.equal(cfgs.download.history,'/api/articles/history?limit=100');
    context.window.MP_MODE={allowed:['login','accounts','articles','download','history','proxy','settings']};
    const filtered=work.allowedCandidateLinks([{platform:'douyin',url:'https://v.douyin.com/a/'},{platform:'wechat',url:'https://mp.weixin.qq.com/s/1'}]);
    assert.deepEqual(filtered,[{platform:'wechat',url:'https://mp.weixin.qq.com/s/1'}]);
}
(async()=>{await clipboardLifecycle();await preferenceRace();await mediaPreferenceSynchronization();await mediaPayloadAndSaveBarrier();await mediaMetadataSurvivesPages();await parserRaces();workspaceGuardsAndHistory();console.log('PASS: clipboard, draft protection, no auto-download, folder/caption synchronization, save barrier, platform metadata, preference races, parser races, Bilibili part identity, workspace guards');})().catch(e=>{console.error(e);process.exitCode=1;});
