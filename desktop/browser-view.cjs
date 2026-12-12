// Each tab owns an unprivileged view. GitHub sign-in is shared only within
// this Electron profile; other browser tabs and previews have isolated storage.
// 主要引用方包括 `bridge-v2.cjs`。
const {WebContentsView,session:electronSession}=require('electron');
const crypto=require('node:crypto');
const githubPartition='persist:modot-github-web';
function githubUrl(value,resource=false) {
  try {
    const url=new URL(value);
    if(url.protocol!=='https:'||url.port||url.username||url.password)return null;
    if(url.hostname==='github.com'||resource&&(
      url.hostname==='github.githubassets.com'||url.hostname.endsWith('.githubusercontent.com')||
      url.hostname==='githubusercontent.com'||url.hostname==='api.github.com'))return url;
  } catch {}
  return null;
}
function githubPage(value) {
  const url=githubUrl(value);
  const match=url?.pathname.match(/^\/([A-Za-z0-9-]{1,39}\/[A-Za-z0-9_.-]{1,100})\/pull\/([1-9][0-9]{0,11})(?:\/(files|checks|commits))?\/?$/);
  if(!match)return null;
  const [,repository,number,section]=match;
  const check=url.searchParams.get('check_run_id');
  const checkId=section==='checks'&&/^[1-9][0-9]{0,17}$/.test(check||'')?check:null;
  const safeUrl='https://github.com/'+repository+'/pull/'+number+(section?'/'+section:'')+(checkId?'?check_run_id='+checkId:'');
  return {repository,number:Number(number),section:section||'conversation',checkId,url:safeUrl};
}
const signInPage=value=>/^\/(login|logout|session|sessions|settings|account|accounts|signup|two-factor|orgs\/[^/]+\/sso)(?:\/|$)/i.test(githubUrl(value)?.pathname||'');
module.exports=function browserController({getWindow,record,publishGitHub=()=>{}}){
  const tabs=new Map();
  let clearingGitHub=false;
  let host=null,visible=null;
  const log=(tab,value)=>{
    if(tab.github)value={operation:value.operation,id:tab.id,url:githubPage(value.url)?.url||'https://github.com/'};
    try{record(value);}catch{tab.notice='浏览操作记录未保存，请核对磁盘空间；未报告引用已留痕';}
  };
  function publish(tab) {
    if(!tab.github)return null;
    const wc=tab.view.webContents;
    const data={...tab.github,id:tab.id,version:tab.version,active:tab.active&&!tab.blocked,
      page:tab.navigating||tab.needsUser||tab.failedUrl||tab.httpStatus>=400?null:githubPage(wc.getURL()),
      status:tab.needsUser||signInPage(wc.getURL())?'needs-user':tab.navigating?'loading':tab.failedUrl||tab.httpStatus>=400?'unavailable':'ready',
      ...(tab.receipt?{receipt:tab.receipt}:{})};
    const fingerprint=JSON.stringify(data);
    if(fingerprint!==tab.published||Date.now()-tab.publishTime>=2000){
      if(publishGitHub(tab.id,{...data,updatedAt:Date.now()})===false)return null;
      tab.published=fingerprint;tab.publishTime=Date.now();
    }
    return data;
  }
  const snapshot=tab=>{
    const {view,id,notice,preview}=tab,wc=view.webContents;
    return {open:true,id,url:tab.failedUrl||wc.getURL(),title:wc.getTitle(),loading:wc.isLoading(),
      canBack:wc.navigationHistory.canGoBack(),canForward:wc.navigationHistory.canGoForward(),
      loadFailed:!!tab.failedUrl,notice,previewId:preview?.id};
  };
  function detach() {
    if(host&&!host.isDestroyed()){
      host.webContents.removeListener('did-start-navigation',closeAll);
      host.webContents.removeListener('render-process-gone',closeAll);
      host.removeListener('closed',closeAll);
    }
    host=null;
  }
  function closeAll() {
    for(const id of tabs.keys())close(id);
    detach();
  }
  function close(id){
    const old=tabs.get(id);
    if(!old)return {open:false};
    tabs.delete(id);
    if(visible===old)visible=null;
    clearInterval(old.timer);
    if(old.github)publishGitHub(id,null);
    try{if(!old.view.webContents.isDestroyed()&&old.view.webContents.debugger.isAttached())old.view.webContents.debugger.detach();}catch{}
    if(host&&!host.isDestroyed())host.contentView.removeChildView(old.view);
    if(!old.view.webContents.isDestroyed())old.view.webContents.close({waitForBeforeUnload:false});
    if(!old.github)old.session.clearStorageData().catch(()=>{});
    if(!tabs.size)detach();
    return {open:false};
  }
  function allowed(value,preview,resource=false,github=false){
    if(github)return !!githubUrl(value,resource);
    try{const u=new URL(value);if(u.username||u.password)return false;
      if(preview){const source=new URL(preview.url);return u.hostname===source.hostname&&u.port===source.port&&(u.protocol===source.protocol||resource&&u.protocol==='ws:'&&source.protocol==='http:');}
      return ['http:','https:'].includes(u.protocol)||resource&&['ws:','wss:'].includes(u.protocol);
    }catch{return false;}
  }
  function load(tab,url){
    const wc=tab.view.webContents;
    tab.failedUrl=undefined;
    tab.notice='';
    return wc.loadURL(url).catch(error=>{
      if(wc.isDestroyed()||error.code==='ERR_ABORTED'||error.errno===-3)return;
      tab.failedUrl=url;
      tab.notice=tab.github?'GitHub 页面未能加载，请重试。':'页面加载失败：'+error.message;
      tab.navigating=false;
      publish(tab);
    });
  }
  async function command(body,{lookupPreview}={}){
    if(!body||typeof body.operation!=='string')throw Error('浏览器操作无效');
    const win=getWindow();if(!win||win.isDestroyed())throw Error('主窗口已关闭');
    if(body.operation==='github-clear'){
      if(clearingGitHub)throw Error('正在清除 GitHub 网页登录。');
      clearingGitHub=true;
      try {
        for(const tab of tabs.values())if(tab.github)close(tab.id);
        const profile=electronSession.fromPartition(githubPartition);
        await profile.clearStorageData();
        await profile.clearCache();
        return {open:false};
      } finally {clearingGitHub=false;}
    }
    if(body.operation==='open'){
      let preview=null;
      if(lookupPreview){
        const owner=win.webContents;
        let navigated=false;
        const invalidate=()=>{navigated=true;};
        owner.once('did-start-navigation',invalidate);
        owner.once('render-process-gone',invalidate);
        try{preview=await lookupPreview();}
        finally{
          if(!owner.isDestroyed()){
            owner.removeListener('did-start-navigation',invalidate);
            owner.removeListener('render-process-gone',invalidate);
          }
        }
        if(navigated||win.isDestroyed()||getWindow()!==win)throw Error('主窗口已变化，请重新打开预览');
        if(preview.state!=='ready')throw Error('所选预览未就绪');
      }
      let github=null;
      if(body.github){
        const {owner,pluginId,pluginRevision}=body.github;
        if(clearingGitHub||preview||typeof owner!=='string'||!/^[A-Za-z0-9_-]{0,100}$/.test(owner)||
          typeof pluginId!=='string'||!/^[A-Za-z0-9._-]{1,160}$/.test(pluginId)||!Number.isSafeInteger(pluginRevision)||pluginRevision<1)
          throw Error('GitHub 工作间身份已变化，请重新打开。');
        github={owner,pluginId,pluginRevision};
      }
      const target=preview?.url||body.url;
      const permits=(url,resource=false)=>allowed(url,preview,resource,github);
      if(!permits(target))throw Error(github?'GitHub 工作间支持 github.com 的 HTTPS 地址。':'请输入有效的 HTTP 或 HTTPS 网页地址');
      if(host&&host!==win)closeAll();
      if(body.id)close(body.id);
      if(!host){
        host=win;
        win.once('closed',closeAll);
        win.webContents.once('did-start-navigation',closeAll);
        win.webContents.once('render-process-gone',closeAll);
      }
      const view=new WebContentsView({webPreferences:{partition:github?githubPartition:'browser-'+crypto.randomUUID(),sandbox:true,
        contextIsolation:true,nodeIntegration:false,nodeIntegrationInSubFrames:false,nodeIntegrationInWorker:false,
        webSecurity:true,webviewTag:false,allowRunningInsecureContent:false,safeDialogs:true,
        safeDialogsMessage:'阻止此页面继续弹出确认框',disableDialogs:false,backgroundThrottling:false}});
      const wc=view.webContents,session=wc.session;
      const value={id:crypto.randomUUID(),view,session,preview,lookupPreview,github,notice:'',timer:null,blocked:false,
        active:false,version:0,navigating:!!github,httpStatus:0};
      tabs.set(value.id,value);
      view.setVisible(false);win.contentView.addChildView(view);
      wc.setWebRTCIPHandlingPolicy('disable_non_proxied_udp');
      session.setPermissionRequestHandler((_wc,_permission,callback)=>callback(false));
      session.setPermissionCheckHandler(()=>false);
      const blockDownload=(event,_item,source)=>{
        if(source!==wc)return;
        event.preventDefault();value.notice='此网页下载未保存。已核验本地应用请使用“打开隔离预览”另存下载。';
        log(value,{operation:'download-blocked',id:value.id,url:wc.getURL()});
      };
      session.on('will-download',blockDownload);
      wc.once('destroyed',()=>session.removeListener('will-download',blockDownload));
      session.webRequest.onBeforeRequest((details,callback)=>{
        const resource=details.resourceType!=='mainFrame';
        if(resource&&(details.url.startsWith('data:')||details.url.startsWith('blob:')))return callback({cancel:false});
        if(!permits(details.url,resource))return callback({cancel:true});
        if(!lookupPreview)return callback({cancel:false});
        lookupPreview(true).then(app=>callback({cancel:app.state!=='ready'||new URL(app.url).origin!==new URL(preview.url).origin}),()=>callback({cancel:true}));
      });
      wc.setWindowOpenHandler(()=>{value.notice='页面请求打开新窗口，已保留在当前浏览器中；可手动输入目标地址。';return {action:'deny'};});
      for(const event of ['will-navigate','will-redirect'])wc.on(event,(event,url)=>{
        if(!permits(url)){
          event.preventDefault();value.notice=github?'此跳转需要在系统浏览器中完成。':'目标地址超出当前浏览范围，未导航';
          if(github){value.needsUser=true;publish(value);}
        }
      });
      wc.on('will-attach-webview',event=>event.preventDefault());
      wc.on('did-start-navigation',(_event,_url,inPage,main)=>{
        if(github&&main&&!inPage){
          value.version++;value.navigating=true;value.receipt=null;value.needsUser=false;publish(value);
        }
      });
      wc.on('did-navigate',(_event,url,status)=>{
        if(value.failedUrl)value.notice='';
        value.failedUrl=undefined;
        value.httpStatus=status;value.navigating=false;publish(value);
        value.location=github?JSON.stringify([githubPage(url),signInPage(url)]):undefined;
        log(value,{operation:'navigate',id:value.id,url});
      });
      wc.on('did-navigate-in-page',(_event,url,main)=>{
        if(!github||!main)return;
        const location=JSON.stringify([githubPage(url),signInPage(url)]);
        if(location!==value.location){
          value.location=location;value.version++;value.receipt=null;publish(value);
        }
      });
      wc.on('did-fail-load',(_event,code,description,url,isMain)=>{
        if(isMain&&code!==-3&&permits(url)){
          value.failedUrl=url;
          value.notice=github?'GitHub 页面未能加载，请重试。':'页面加载失败：'+description;
          value.navigating=false;publish(value);
        }
      });
      wc.on('render-process-gone',()=>{value.notice='网页进程已退出；可显式重新打开';value.blocked=true;view.setVisible(false);publish(value);});
      if(lookupPreview){value.timer=setInterval(async()=>{try{const app=await lookupPreview(true);if(tabs.has(value.id)&&app.state!=='ready'){value.blocked=true;value.notice='本地预览已失效，页面已停止';view.setVisible(false);wc.stop();}}catch{if(tabs.has(value.id)){value.blocked=true;value.notice='预览授权已变化，页面已停止';view.setVisible(false);wc.stop();}}},2000);value.timer.unref();}
      // Navigation errors are visible state, not an exception which discards
      // the page's address and user's draft.
      void load(value,target);
      log(value,{operation:'open',id:value.id,url:target,previewId:preview?.id});
      return snapshot(value);
    }
    if(body.operation==='close')return close(body.id);
    const value=tabs.get(body.id);
    if(!value||host!==win)throw Error('浏览器实例已变化，请重新打开');
    const wc=value.view.webContents;
    if(body.operation==='github-capture'){
      const state=publish(value);
      return state?.active&&state.owner===body.owner?{id:value.id,version:state.version}:null;
    }
    if(body.operation==='github-authority'){
      const {owner,pluginId,pluginRevision}=body;
      if(!value.github||value.github.owner!==owner||value.github.pluginId!==pluginId||
        !Number.isSafeInteger(pluginRevision)||pluginRevision<value.github.pluginRevision)
        throw Error('GitHub 连接身份已变化。');
      value.github.pluginRevision=pluginRevision;
      publish(value);
      return snapshot(value);
    }
    if(body.operation==='github-navigate'){
      const current=publish(value),target=githubPage(body.url);
      if(!current?.active||current.owner!==body.owner||current.version!==body.version||!current.page||
        !target||target.url!==body.url||!['files','checks'].includes(target.section)||
        target.repository.toLowerCase()!==current.page.repository.toLowerCase()||target.number!==current.page.number)
        return {outcome:'stale'};
      await load(value,target.url);
      if(!tabs.has(value.id)||!value.active)return {outcome:'stale'};
      if(value.needsUser||signInPage(wc.getURL()))return {outcome:'needs-user'};
      if(value.version!==body.version+1)return {outcome:'stale'};
      if(value.failedUrl||value.httpStatus!==200||githubPage(wc.getURL())?.url!==target.url)return {outcome:'missing'};
      // Verify the site's active section or selected check, returning no DOM text.
      const selected=await wc.executeJavaScript(`((target)=>{
        const pathMatches=link=>link?.pathname===new URL(target.url).pathname;
        if(target.checkId)return [...document.querySelectorAll('#js-selected-check-run a')].some(link=>
          link.pathname.endsWith('/job/'+target.checkId)||(pathMatches(link)&&new URL(link.href).searchParams.get('check_run_id')===target.checkId));
        return [...document.querySelectorAll('a[aria-current="page"]')].some(pathMatches);
      })(${JSON.stringify(target)})`).catch(()=>false);
      if(!tabs.has(value.id)||!value.active||value.version!==body.version+1||githubPage(wc.getURL())?.url!==target.url)
        return {outcome:'stale'};
      if(selected!==true)return {outcome:'missing'};
      value.receipt={id:body.requestId,url:target.url,version:value.version};
      if(!publish(value))return {outcome:'missing'};
      return {outcome:'opened'};
    }
    if(body.operation==='bounds'){
      const {x,y,width,height}=body;
      if(![x,y,width,height].every(n=>Number.isFinite(n)&&n>=0&&n<=20000))throw Error('浏览器区域无效');
      // BrowserPane reports CSS pixels. Electron child views are positioned in window DIPs.
      const zoom=win.webContents.getZoomFactor(),size=win.getContentBounds();
      const left=Math.min(size.width,Math.round(x*zoom)),top=Math.min(size.height,Math.round(y*zoom));
      const right=Math.min(size.width,Math.round((x+width)*zoom)),bottom=Math.min(size.height,Math.round((y+height)*zoom));
      value.view.setBounds({x:left,y:top,width:right-left,height:bottom-top});
      const show=!!body.visible&&right>left&&bottom>top&&!value.blocked;
      if(show){
        if(visible&&visible!==value)visible.view.setVisible(false);
        visible=value;
      }else if(visible===value)visible=null;
      value.view.setVisible(show);
      value.active=body.active===true;
      publish(value);
      return snapshot(value);
    }
    if(body.operation==='navigate'){
      if(!allowed(body.url,value.preview,false,value.github))throw Error(value.github?'请在系统浏览器中打开站外地址。':'地址超出当前浏览范围');
      await load(value,body.url);
    }else if(body.operation==='back'){if(wc.navigationHistory.canGoBack())wc.navigationHistory.goBack();}
    else if(body.operation==='forward'){if(wc.navigationHistory.canGoForward())wc.navigationHistory.goForward();}
    else if(body.operation==='refresh'){
      // Failed navigation can leave Chromium on the previously committed URL.
      if(value.failedUrl)await load(value,value.failedUrl);
      else{value.notice='';wc.reload();}
    }
    else if(body.operation==='quote'){
      if(value.failedUrl)throw Error('当前页面未加载，请重试后再引用');
      if(value.preview&&value.lookupPreview){const app=await value.lookupPreview(true);if(app.state!=='ready')throw Error('页面来源已失效，未生成引用');}
      if(value.github&&signInPage(wc.getURL()))throw Error('登录和账号管理页面不能引用。');
      const version=value.version;
      const quote=await wc.executeJavaScript(`(()=>{const selected=String(window.getSelection()||'');const text=selected||(${value.github?'""':"document.body?.innerText||''"});return {url:location.href,title:document.title,text:text.slice(0,12000),selection:!!selected,complete:text.length<=12000};})()`);
      if(!tabs.has(value.id)||version!==value.version||!allowed(quote.url,value.preview,false,value.github))throw Error('页面已经变化，未生成引用');
      if(value.github){
        if(!quote.selection)throw Error('请先在网页中选中要引用的文字。');
        const url=githubUrl(quote.url);
        if(signInPage(quote.url))throw Error('登录和账号管理页面不能引用。');
        quote.url=githubPage(quote.url)?.url||url.origin+url.pathname;
      }
      const evidence={...quote,at:new Date().toISOString(),browserId:value.id,previewId:value.preview?.id,previewRevision:value.preview?.revision};
      if(value.github)log(value,{operation:'quote',url:evidence.url});
      else record({operation:'quote',...evidence});
      return evidence;
    }else if(body.operation!=='state')throw Error('没有此浏览器操作');
    return snapshot(value);
  }
  // ─────────────────── 内置浏览器 CDP 零干扰操控（不抢主桌面键鼠/焦点） ───────────────────
  let cdpSnapSeq=0;
  function ensureDebugger(wc){
    if(wc.isDestroyed())throw Error('内置浏览器标签页已关闭');
    if(!wc.debugger.isAttached())wc.debugger.attach('1.3');
    return wc.debugger;
  }
  function cdpKeyDef(name){
    const k=String(name||'').trim();
    const low=k.toLowerCase();
    const special={
      enter:{key:'Enter',code:'Enter',keyCode:13},return:{key:'Enter',code:'Enter',keyCode:13},
      esc:{key:'Escape',code:'Escape',keyCode:27},escape:{key:'Escape',code:'Escape',keyCode:27},
      tab:{key:'Tab',code:'Tab',keyCode:9},backspace:{key:'Backspace',code:'Backspace',keyCode:8},
      delete:{key:'Delete',code:'Delete',keyCode:46},del:{key:'Delete',code:'Delete',keyCode:46},
      space:{key:' ',code:'Space',keyCode:32},
      up:{key:'ArrowUp',code:'ArrowUp',keyCode:38},down:{key:'ArrowDown',code:'ArrowDown',keyCode:40},
      left:{key:'ArrowLeft',code:'ArrowLeft',keyCode:37},right:{key:'ArrowRight',code:'ArrowRight',keyCode:39},
      home:{key:'Home',code:'Home',keyCode:36},end:{key:'End',code:'End',keyCode:35},
      pageup:{key:'PageUp',code:'PageUp',keyCode:33},pagedown:{key:'PageDown',code:'PageDown',keyCode:34},
    };
    if(special[low])return special[low];
    if(k.length===1){
      const upper=k.toUpperCase();
      return {key:k,code:/^[A-Z]$/.test(upper)?'Key'+upper:/^[0-9]$/.test(upper)?'Digit'+upper:'',keyCode:upper.charCodeAt(0)};
    }
    return {key:k,code:k,keyCode:0};
  }
  async function cdpDispatchInputSteps(dbg,steps){
    let completed=0;
    for(const step of (Array.isArray(steps)?steps:[])){
      const kind=String(step?.action||step?.type||'').toLowerCase();
      if(kind==='move'){
        await dbg.sendCommand('Input.dispatchMouseEvent',{type:'mouseMoved',x:Number(step.x||0),y:Number(step.y||0)});
      }else if(kind==='click'||kind==='click_at'||kind==='double_click'||kind==='right_click'){
        const x=Number(step.x||0),y=Number(step.y||0);
        const button=kind==='right_click'?'right':'left';
        const clicks=kind==='double_click'?2:1;
        await dbg.sendCommand('Input.dispatchMouseEvent',{type:'mouseMoved',x,y});
        for(let c=1;c<=clicks;c++){
          await dbg.sendCommand('Input.dispatchMouseEvent',{type:'mousePressed',x,y,button,clickCount:c});
          await dbg.sendCommand('Input.dispatchMouseEvent',{type:'mouseReleased',x,y,button,clickCount:c});
        }
      }else if(kind==='drag'){
        const x1=Number(step.from_x??step.from?.[0]??0),y1=Number(step.from_y??step.from?.[1]??0);
        const x2=Number(step.to_x??step.to?.[0]??0),y2=Number(step.to_y??step.to?.[1]??0);
        const segs=Math.max(4,Math.min(20,Number(step.steps||8)));
        await dbg.sendCommand('Input.dispatchMouseEvent',{type:'mouseMoved',x:x1,y:y1});
        await dbg.sendCommand('Input.dispatchMouseEvent',{type:'mousePressed',x:x1,y:y1,button:'left',clickCount:1});
        for(let i=1;i<=segs;i++){
          const ix=x1+(x2-x1)*i/segs,iy=y1+(y2-y1)*i/segs;
          await dbg.sendCommand('Input.dispatchMouseEvent',{type:'mouseMoved',x:ix,y:iy,button:'left',buttons:1});
        }
        await dbg.sendCommand('Input.dispatchMouseEvent',{type:'mouseReleased',x:x2,y:y2,button:'left',clickCount:1});
      }else if(kind==='scroll_at'){
        const x=Number(step.x||0),y=Number(step.y||0);
        const deltaY=-Number(step.delta??-120);
        await dbg.sendCommand('Input.dispatchMouseEvent',{type:'mouseWheel',x,y,deltaX:0,deltaY});
      }else if(kind==='type_text'){
        await dbg.sendCommand('Input.insertText',{text:String(step.text||'')});
      }else if(kind==='keypress'){
        const parts=String(step.key||step.keys||'').split('+').map(s=>s.trim()).filter(Boolean);
        let modifiers=0;
        const mainParts=[];
        for(const p of parts){
          const low=p.toLowerCase();
          if(low==='alt'||low==='menu')modifiers|=1;
          else if(low==='ctrl'||low==='control')modifiers|=2;
          else if(low==='meta'||low==='win')modifiers|=4;
          else if(low==='shift')modifiers|=8;
          else mainParts.push(p);
        }
        const def=cdpKeyDef(mainParts[0]||parts[parts.length-1]||'');
        await dbg.sendCommand('Input.dispatchKeyEvent',{type:'rawKeyDown',modifiers,key:def.key,code:def.code,windowsVirtualKeyCode:def.keyCode,nativeVirtualKeyCode:def.keyCode});
        if(def.key.length===1&&!(modifiers&6)){
          await dbg.sendCommand('Input.dispatchKeyEvent',{type:'char',modifiers,text:def.key,unmodifiedText:def.key});
        }
        await dbg.sendCommand('Input.dispatchKeyEvent',{type:'keyUp',modifiers,key:def.key,code:def.code,windowsVirtualKeyCode:def.keyCode,nativeVirtualKeyCode:def.keyCode});
      }else if(kind==='wait_ms'){
        const ms=Math.max(0,Math.min(5000,Number(step.ms||100)));
        await new Promise(r=>setTimeout(r,ms));
      }else{
        throw Error('不支持的内置浏览器输入动作：'+kind);
      }
      completed++;
    }
    return completed;
  }
  function cdpList(query=''){
    const q=String(query||'').trim().toLowerCase();
    const out=[];
    for(const tab of tabs.values()){
      const wc=tab.view.webContents;
      if(wc.isDestroyed())continue;
      const url=tab.failedUrl||wc.getURL();
      const title=wc.getTitle()||url;
      if(q&&!title.toLowerCase().includes(q)&&!url.toLowerCase().includes(q))continue;
      out.push({id:tab.id,title,url,active:tab.active,blocked:tab.blocked,loading:wc.isLoading(),
        previewId:tab.preview?.id||null,isGithub:!!tab.github});
    }
    return {ok:true,tabs:out};
  }
  async function cdpObserve(id,{capture='none',crop_bounds=null,element_id=null,max_nodes=160}={}){
    const tab=tabs.get(id);
    if(!tab||tab.view.webContents.isDestroyed())return {ok:false,errorCode:'window_closed',error:'目标内置浏览器标签页已关闭'};
    const wc=tab.view.webContents;
    if(tab.blocked)return {ok:false,errorCode:'tab_blocked',error:'目标标签页已停止或不可用'};
    if(tab.github&&signInPage(wc.getURL()))return {ok:false,errorCode:'signin_protected',error:'GitHub 登录与账号页受保护，不执行自动观测'};
    const dbg=ensureDebugger(wc);
    const t0=Date.now();
    let axCount=0;
    try{
      await dbg.sendCommand('Accessibility.enable');
      const ax=await dbg.sendCommand('Accessibility.getFullAXTree',{depth:6});
      axCount=(ax.nodes||[]).length;
    }catch{}
    const limit=Math.max(10,Math.min(Number(max_nodes)||160,400));
    const domResult=await wc.executeJavaScript(`((limit)=>{
      const els=[...document.querySelectorAll('button,a[href],input,textarea,select,canvas,[role],[contenteditable="true"],h1,h2,h3')];
      const out=[];
      for(let i=0;i<els.length&&out.length<limit;i++){
        const el=els[i];
        const r=el.getBoundingClientRect();
        if(r.width<=0&&r.height<=0)continue;
        const tag=el.tagName.toLowerCase();
        const role=el.getAttribute('role')||(tag==='a'?'Hyperlink':tag==='button'?'Button':tag==='canvas'?'Canvas':(tag==='input'||tag==='textarea')?'Edit':tag==='select'?'ComboBox':tag);
        const name=(el.getAttribute('aria-label')||el.innerText||el.value||el.getAttribute('placeholder')||el.id||'').trim().slice(0,160);
        const pats=[];
        if(tag==='button'||tag==='a'||role==='button'||el.onclick)pats.push('Invoke');
        if(tag==='input'||tag==='textarea'||el.isContentEditable)pats.push('Value');
        if(tag==='select'||tag==='option')pats.push('SelectionItem');
        if(tag==='canvas')pats.push('CanvasCoordinates');
        const modotId='modot_el_'+out.length;
        el.setAttribute('data-modot-el',modotId);
        out.push({elementId:modotId,role,name,aid:el.id||'',enabled:!el.disabled,
          offscreen:(r.bottom<0||r.right<0||r.top>window.innerHeight||r.left>window.innerWidth),
          patterns:pats,bounds:[Math.round(r.left),Math.round(r.top),Math.round(r.width),Math.round(r.height)],
          ...(typeof el.value==='string'&&el.type!=='password'?{value:el.value.slice(0,200)}:{})});
      }
      return {title:document.title,url:location.href,viewport:[window.innerWidth,window.innerHeight],controls:out};
    })(${limit})`);
    cdpSnapSeq++;
    const snapVer='bv_'+String(cdpSnapSeq).padStart(4,'0');
    tab.cdpSnapshots=tab.cdpSnapshots||new Map();
    tab.cdpSnapshots.set(snapVer,domResult.controls);
    if(tab.cdpSnapshots.size>12){const first=tab.cdpSnapshots.keys().next().value;tab.cdpSnapshots.delete(first);}
    let image=null,captureError=null;
    if(capture==='window'||capture==='region'){
      try{
        let clip=null;
        if(capture==='region'){
          let rect=Array.isArray(crop_bounds)&&crop_bounds.length===4?crop_bounds:null;
          if(!rect&&element_id){
            const hit=domResult.controls.find(c=>c.elementId===element_id);
            if(hit)rect=hit.bounds;
          }
          if(rect)clip={x:Math.max(0,Number(rect[0])),y:Math.max(0,Number(rect[1])),width:Math.max(1,Number(rect[2])),height:Math.max(1,Number(rect[3])),scale:1};
        }
        let pngBuf=null;
        try{
          const shot=await Promise.race([
            dbg.sendCommand('Page.captureScreenshot',{format:'png',...(clip?{clip}:{})}),
            new Promise((_,rej)=>setTimeout(()=>rej(new Error('cdp_screenshot_timeout')),1500)),
          ]);
          pngBuf=Buffer.from(shot.data,'base64');
        }catch{
          const nativeImg=await Promise.race([
            wc.capturePage(clip?{x:Math.round(clip.x),y:Math.round(clip.y),width:Math.round(clip.width),height:Math.round(clip.height)}:undefined),
            new Promise((_,rej)=>setTimeout(()=>rej(new Error('capture_page_timeout')),1500)),
          ]);
          pngBuf=nativeImg.toPNG();
        }
        if(pngBuf&&pngBuf.length>=24){
          const w=pngBuf.readUInt32BE(16),h=pngBuf.readUInt32BE(20);
          const hash=crypto.createHash('sha256').update(pngBuf).digest('hex');
          image={name:`tab_${id.slice(0,8)}_${snapVer}.png`,bytes:pngBuf.length,hash,mime:'image/png',format:'PNG',
            width:w,height:h,data_url:'data:image/png;base64,'+pngBuf.toString('base64'),
            source:{kind:'desktop-capture',targetId:'tab:'+id,captureMode:capture,crop:clip?[clip.x,clip.y,clip.width,clip.height]:null}};
        }
      }catch(e){captureError=e.message||String(e);}
    }
    return {ok:true,targetId:'tab:'+id,snapshotVersion:snapVer,title:domResult.title,url:domResult.url,
      viewport:{w:domResult.viewport[0],h:domResult.viewport[1]},axNodeCount:axCount,
      elapsedMs:Date.now()-t0,controlCount:domResult.controls.length,controls:domResult.controls,
      ...(image?{image}:{}),...(captureError?{captureError}:{})};
  }
  async function cdpAct(id,spec={}){
    const tab=tabs.get(id);
    if(!tab||tab.view.webContents.isDestroyed())return {ok:false,errorCode:'window_closed',error:'目标内置浏览器标签页已关闭'};
    const wc=tab.view.webContents;
    if(tab.blocked)return {ok:false,errorCode:'tab_blocked',error:'目标标签页已停止或不可用'};
    if(tab.github&&signInPage(wc.getURL()))return {ok:false,errorCode:'signin_protected',error:'GitHub 登录与账号页受保护，不执行自动操作'};
    const dbg=ensureDebugger(wc);
    if(Array.isArray(spec.input_steps)&&spec.input_steps.length){
      const completed=await cdpDispatchInputSteps(dbg,spec.input_steps);
      return {ok:true,status:'completed_by_cdp_input',completedStepIndex:completed,totalSteps:spec.input_steps.length,
        inputOccupied:false,focusStolenByApp:false};
    }
    const action=String(spec.action||'').toLowerCase();
    if(['move','click','click_at','double_click','right_click','drag','scroll_at','type_text','keypress','wait_ms'].includes(action)){
      const completed=await cdpDispatchInputSteps(dbg,[spec]);
      return {ok:true,status:'completed_by_cdp_input',completedStepIndex:completed,totalSteps:1,
        inputOccupied:false,focusStolenByApp:false};
    }
    if(action==='navigate'){
      if(!allowed(spec.value,tab.preview,false,tab.github))return {ok:false,errorCode:'navigation_denied',error:'目标地址超出当前标签页允许范围'};
      await load(tab,spec.value);
      return {ok:true,status:'navigated',url:wc.getURL(),inputOccupied:false,focusStolenByApp:false};
    }
    const elId=String(spec.element_id||'');
    const value=spec.value??'';
    const outcome=await wc.executeJavaScript(`((elId,action,value)=>{
      const el=elId?document.querySelector('[data-modot-el="'+CSS.escape(elId)+'"]'):null;
      if(!el)return {ok:false,errorCode:'element_not_found',error:'未在当前页面找到目标元素，请先重新观测'};
      if(action==='invoke'||action==='toggle'){el.click();return {ok:true,status:'control_acted',action};}
      if(action==='set_value'){
        el.focus();
        const proto=el.tagName==='TEXTAREA'?HTMLTextAreaElement.prototype:HTMLInputElement.prototype;
        const setter=Object.getOwnPropertyDescriptor(proto,'value')?.set;
        if(setter)setter.call(el,String(value));else el.value=String(value);
        el.dispatchEvent(new Event('input',{bubbles:true}));
        el.dispatchEvent(new Event('change',{bubbles:true}));
        return {ok:true,status:'control_acted',action,verifiedValue:String(el.value||''),valueMatched:String(el.value||'')===String(value)};
      }
      if(action==='select'){
        if(el.tagName==='SELECT'){el.value=String(value);el.dispatchEvent(new Event('change',{bubbles:true}));}
        else el.click();
        return {ok:true,status:'control_acted',action};
      }
      if(action==='scroll'){
        const dir=String(value||'down').toLowerCase();
        el.scrollBy(dir==='right'?300:dir==='left'?-300:0,dir==='up'?-300:300);
        return {ok:true,status:'control_acted',action};
      }
      return {ok:false,errorCode:'unsupported_action',error:'不支持的页面动作：'+action};
    })(${JSON.stringify(elId)},${JSON.stringify(action)},${JSON.stringify(value)})`);
    return {...outcome,inputOccupied:false,focusStolenByApp:false};
  }
  return {command,close,cdpList,cdpObserve,cdpAct};
};
