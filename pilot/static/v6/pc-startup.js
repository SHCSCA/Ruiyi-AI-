/* One authenticated document, one optional early read. No persistent browser state. */
(() => {
  'use strict';
  const node=document.getElementById('pilotBootData');
  if(!node||node.type!=='application/json')return;
  const root=document.documentElement.dataset;
  const validDay=s=>typeof s==='string'&&/^\d{4}-\d\d-\d\d$/.test(s)&&
    Number.isFinite(Date.parse(s))&&new Date(s).toISOString().slice(0,10)===s;
  let raw;
  try{raw=JSON.parse(node.textContent);}catch{return;}
  node.remove();
  const scope=raw?.scope, user=raw?.user, store=scope?.stores?.[0], windowDates=store?.operating_window;
  if(raw?.version!==1||scope?.status!=='ready'||scope?.multi_store_enabled!==false||
     !Array.isArray(scope.stores)||scope.stores.length!==1||!store||
     !Number.isSafeInteger(scope.release_id)||scope.release_id<1||String(scope.release_id)!==root.v6Release||
     scope.release_id!==store.release_id||root.v6Stage!=='preview'||scope.stage!==root.v6Stage||
     store.stage!==scope.stage||store.store_id!==root.v6Store||String(root.v6Store).toLowerCase()!=='gotonovo-us'||
     root.v6Pg===undefined||store.marketplace!=='US'||store.currency!=='USD'||!Array.isArray(store.categories)||
     scope.timezone!=='America/Los_Angeles'||scope.today!==root.pilotToday||!validDay(scope.today)||
     !validDay(windowDates?.start_date)||!validDay(windowDates.end_date)||windowDates.start_date>windowDates.end_date||
     windowDates.start_date!==root.pilotStart||windowDates.end_date>scope.today||
     (scope.closed_through??'')!==(root.pilotClosed||'')||
     (scope.closed_through!=null&&(!validDay(scope.closed_through)||scope.closed_through>windowDates.end_date||
       scope.closed_through<windowDates.start_date||scope.closed_through>=scope.today))||
     scope.server_time!==root.serverTime||typeof scope.server_time!=='string'||!Number.isFinite(Date.parse(scope.server_time))||
     scope.server_time.slice(0,10)!==scope.today||!/(?:Z|[+-]\d{2}:\d{2})$/.test(scope.server_time)||
     !user||typeof user.user_id!=='string'||!/^[a-z0-9][a-z0-9_.-]{2,63}$/.test(user.user_id)||
     !['viewer','operator','admin'].includes(user.role))return;
  const pt=new Intl.DateTimeFormat('sv-SE',{timeZone:scope.timezone,year:'numeric',month:'2-digit',day:'2-digit'});
  if(pt.format(Date.parse(scope.server_time))!==scope.today)return;
  // Check the document's signed-in business scope before the optional GET.
  // The normal /stores reader performs the same checks before rendering.
  const focus=window.RuiyiFocus;
  if(focus?.release_kind==='focus'){
    const bound=store.business_scope;
    const members=(a,b,n)=>Array.isArray(a)&&Array.isArray(b)&&a.length===n&&b.length===n&&
      new Set(a).size===n&&a.every(id=>typeof id==='string'&&/^[A-Z0-9]{10}$/.test(id)&&b.includes(id));
    const stamped=value=>typeof value==='string'&&validDay(value.slice(0,10))&&
      /^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)$/.test(value)&&Number.isFinite(Date.parse(value));
    if(focus.enabled!==true||bound?.enabled!==true||store.release_kind!=='focus'||bound.release_kind!=='focus'||
       !/^[a-f0-9]{64}$/.test(focus.scope_id)||focus.scope_id!==bound.scope_id||store.scope_id!==focus.scope_id||
       !members(focus.parents,bound.parents,4)||!members(focus.children,bound.children,28)||
       focus.parents.some(id=>focus.children.includes(id))||store.release_id<=1000000000||store.release_id>=2000000000||
       !Number.isSafeInteger(store.legacy_release_id)||store.legacy_release_id<1||store.legacy_release_id>=1000000001||
       !validDay(store.effective_day)||store.effective_day<=windowDates.start_date||store.effective_day>windowDates.end_date||
       !stamped(store.published_at)||!stamped(store.product_received_at)||
       Date.parse(store.product_received_at)>Date.parse(store.published_at)||
       Date.parse(store.published_at)>Date.parse(scope.server_time)||
       pt.format(Date.parse(store.product_received_at))!==windowDates.end_date||
       pt.format(Date.parse(store.published_at))!==windowDates.end_date)return;
  }

  const initial=location.href;
  const ctrl=new AbortController();
  let target=null, work=null;
  const cancel=()=>{ctrl.abort();work=null;};
  function start(){
    const args=new URLSearchParams(location.search);
    const view=args.get('view')||'overview';
    if(location.pathname!=='/workbench'||location.hash||args.get('view')===''||args.get('preset')===''||
       (args.has('preset')&&(args.has('start_date')||args.has('end_date')))||
       !['overview','asin-matrix'].includes(view)||
       [...args.keys()].some(k=>!['view','preset','start_date','end_date'].includes(k)||args.getAll(k).length!==1))return;
    const preset=args.get('preset');
    const range=preset?scope.periods?.[preset]:args.has('start_date')||args.has('end_date')?
      {start_date:args.get('start_date'),end_date:args.get('end_date')}:scope.periods?.['30d'];
    if(!validDay(range?.start_date)||!validDay(range.end_date)||range.start_date>range.end_date||
       range.start_date<windowDates.start_date||range.end_date>windowDates.end_date||
       Date.parse(range.end_date)-Date.parse(range.start_date)>364*86400000)return;
    const dates={start_date:range.start_date,end_date:range.end_date};
    const matrix=view==='asin-matrix';
    const query=matrix?
      {store_id:store.store_id,...dates,release_id:scope.release_id,category:'ALL',search:'',stage:'ALL',
       alert_filter:'ALL',sort_by:'sales_desc',view:'parent',page:1,page_size:25,summary_only:true,first_family:true}:
      {store_id:store.store_id,release_id:scope.release_id,category:'ALL',metric_mode:'orders',...dates,
       paired:true,include_parent_index:false};
    const path=matrix?'/api/v1/ads/parent-matrix':'/api/v1/overview/summary-cards';
    target=path+'?'+new URLSearchParams(query);
    work=fetch(target,{method:'GET',cache:'no-store',credentials:'same-origin',signal:ctrl.signal,
      priority:'high'}).catch(()=>null);
  }
  try{start();}catch{cancel();}
  // Return the response only to the exact, unmodified initial request.
  // All normal role, publication and scope validation still runs.
  window.PilotInitialRead=()=>{
    delete window.PilotInitialRead;
    if(initial!==location.href||ctrl.signal.aborted){cancel();return null;}
    return {scope,user,cancel,consume(url,signal){
      if(!work||url!==target||signal?.aborted){cancel();return null;}
      const response=work;
      work=null;
      signal?.addEventListener('abort',cancel,{once:true});
      return response;
    }};
  };
  window.addEventListener('pagehide',cancel,{once:true});
})();
