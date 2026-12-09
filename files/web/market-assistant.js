'use strict';
let marketLoading=false,marketLoadedAt=0,marketKey='',marketQueued=false,aiChoice=null,marketRenderedKey='';
let boostCheckPending=false,boostActionPending=false;
let feedActionPending=false,boostSettingsKey='',boostRenderedKey='',boostEventCount=null;
let marketDirection='buy',marketShown=24,feedCategoryKey='',feedSettingsKey='',feedEventCount=null,marketPrefsFromDisk=false,marketPrefsHydrated=false;
const marketData={buy:null,sell:null},marketErrors={buy:'',sell:''};
const marketFields={minimum:'opportunities-minimum',budget:'opportunities-budget',min_return:'opportunities-return',min_activity:'opportunities-activity',max_age:'opportunities-age',quality:'opportunities-quality',order:'opportunities-order',query:'opportunities-query',fee:'opportunities-fee',undercut:'opportunities-undercut',goal_only:'opportunities-goal'};
const marketPrefs={buy:{minimum:'100000',budget:'0',min_return:'10',min_activity:'0',max_age:'15',quality:'any',categories:null,order:'profit',query:'',fee:'5',undercut:'1',goal_only:false},sell:{minimum:'100000',budget:'0',min_return:'10',min_activity:'0',max_age:'15',quality:'any',categories:null,order:'profit',query:'',fee:'5',undercut:'1',goal_only:false}};
function opportunityKey(row,region){return JSON.stringify([region,row.item.id,row.checked,row.lot?.total_price,row.investment,row.lots_count,row.target,row.profit]);}
function selectionKey(direction){return JSON.stringify([state?.region,marketPrefs[direction],direction==='sell'?(state?.trades?.open||[]).map(r=>[r.id,r.quantity,r.buy_price,r.planned_price,r.fee]):null,direction==='sell'?state?.trades?.error:null]);}
function saveMarketPrefs(){
  if(!$('opportunities-filters').checkValidity())return false;
  for(const [key,id] of Object.entries(marketFields))marketPrefs[marketDirection][key]=key==='goal_only'?$(id).checked:$(id).value;
  try{localStorage.setItem('aucowner.market-filters',JSON.stringify(marketPrefs));}catch{}
  marketShown=24;return true;
}
function showMarketPrefs(){
  for(const [key,id] of Object.entries(marketFields)){if(key==='goal_only')$(id).checked=marketPrefs[marketDirection][key];else $(id).value=['query','order','quality'].includes(key)?marketPrefs[marketDirection][key]:wholeInput(marketPrefs[marketDirection][key]);}
  $('feed-controls').hidden=marketDirection!=='buy';
  $('market-refresh-inventory').hidden=marketDirection!=='sell';
  $('opportunities-budget-field').hidden=marketDirection==='sell';$('opportunities-fee-field').hidden=marketDirection==='sell';$('opportunities-goal-field').hidden=marketDirection!=='sell';
  $('opportunities-ai').hidden=marketDirection!=='buy';$('opportunities-mode').value=marketDirection;
  $('opportunities-mode-note').textContent=marketDirection==='buy'?'Покупка: прибыль за выбранный набор до 5 лотов после указанной комиссии.':'Продажа: каждая открытая партия из журнала; комиссия берётся из этой покупки. Остаток — по журналу.';
}
function refreshItemStatus(id,region){
  const batch=state.market_refresh;if(!batch||batch.region!==region)return '';
  const row=batch.rows.find(r=>r.id===id);if(!row)return '';
  return row.status==='checking'?'<p class="selection-warning">Проверяем в игровом API… До окончания показан предыдущий снимок.</p>':row.status==='queued'?'<p class="fine">В очереди на перепроверку · пока показан предыдущий снимок</p>':row.status==='updated'?'<p class="fine positive">Перепроверено: '+esc(when(row.checked))+'</p>':'';
}
function renderMarketRefresh(){
  const batch=state.market_refresh||{active:false,rows:[]},same=batch.region===state.region,rows=same?batch.rows:[];
  const cell=marketData[marketDirection],shown=cell?.key===selectionKey(marketDirection)?cell.data.items.filter(r=>Date.parse(r.expires_at)>Date.now()).slice(0,marketShown):[];
  $('market-refresh-shown').disabled=Boolean(state.market_refresh?.active)||!shown.length;
  $('market-refresh-inventory').disabled=Boolean(state.market_refresh?.active)||!(state.trades?.open||[]).some(r=>r.region===state.region);
  $('market-refresh-stop').hidden=!batch.active;
  $('market-refresh-details').hidden=!rows.length;
  $('market-refresh-progress').hidden=!rows.length;
  if(!rows.length)return;
  const ok=rows.filter(r=>r.status==='updated').length,errors=rows.filter(r=>r.status==='error').length,cancelled=rows.filter(r=>r.status==='cancelled').length,current=rows.find(r=>r.status==='checking');
  $('market-refresh-progress').textContent=`${batch.active?'Обновление рынка':'Перепроверка завершена'} · обновлено ${ok}/${rows.length} · ошибок ${errors}${cancelled?' · не завершено '+cancelled:''}${current?' · '+current.name:''}${batch.active?'. Основной сканер работает независимо; отслеживание проверяется между предметами.':''}`;
  const labels={queued:'В очереди',checking:'Проверяем…',updated:'Обновлено',error:'Ошибка — прежние данные неактуальны',cancelled:'Не завершено'};
  $('market-refresh-log').innerHTML=rows.map(r=>`<p class="fine"><b>${esc(r.name)}</b> · ${esc(labels[r.status]||r.status)}${r.checked?' · лоты '+esc(when(r.checked))+' · история '+esc(when(r.sales_checked)):''}${r.error?' · '+esc(r.error):''}</p>`).join('');
}
async function startMarketRefresh(scope,ids){
  if(!state.secondary_connected){$('credential-profile').value='secondary';$('client-id').value=state.api_profiles?.secondary?.client_id||'';$('credentials').showModal();return;}
  try{await api('/api/selection-refresh',{scope,ids,region:state.region});await poll();toast('Перепроверка поставлена в очередь.');}
  catch(error){toast(error.message);}
}
function selectionCard(row,direction,region){
  const sell=direction==='sell',chosen=aiChoice===opportunityKey(row,region),tone=row.preliminary?'warn':'positive';
  const warnings=row.warnings?.length?`<p class="selection-warning">Предварительно: ${row.warnings.map(esc).join('. ')}.</p>`:'<p class="fine positive">Полная история 48 ч · ≥10 сделок · сопоставимый вариант</p>';
  const goal=sell?(row.goal_reached===true?'<span class="positive">Ориентир не ниже вашей цели</span>':row.goal_reached===false?'<span>Ориентир ниже вашей цели</span>':'<span>Достижение цели не подтверждено</span>'):'';
  const purchase=sell?'':`<p class="selection-purchase">Купить ${dec(row.lots_count??1)} лотов: суммарно <b>${preciseMoney(row.investment)}</b></p>`;
  const multiple=!sell&&row.lots_count>1?'<p class="selection-warning">Несколько лотов: продажа займёт больше времени</p>':'';
  const lowResale=row.low_resale?`<div class="selection-low-resale"><b>НИЗКАЯ ВЕРОЯТНОСТЬ ПЕРЕПРОДАЖИ</b><p>${!row.regular?'Редкий или нерегулярный предмет. ':''}${row.recent<10?'Мало сделок за 48 ч.':''}</p></div>`:'';
  const days=Number.isFinite(row.expected_days)?'≈ '+(row.expected_days>0&&row.expected_days<.01?'менее 0,01':row.expected_days.toLocaleString('ru-RU',{maximumFractionDigits:2}))+' дн. до продажи':'Срок продажи не оценён: нет продаж за 48 ч.';
  const pace=`<p class="selection-pace">${days}<br>Прибыль в сутки: <b>${preciseMoney(row.profit_per_day)}</b><br><small>Оценка по очереди лотов и активности. Фактический срок может отличаться.</small></p>`;
  return `<article class="market-card selection-card">${itemName(row.item,'h3')}<small>${esc(region)} · ${esc(row.item.id)}${sell?' · партия от '+esc(when(row.bought_at)):''}</small>${chosen?'<span class="positive">Выбор ИИ</span>':''}${refreshItemStatus(row.item.id,region)}
    ${lowResale}${purchase}${multiple}<p class="market-profit ${tone}">+${preciseMoney(row.profit)} <small>за ${sell?'остаток партии':'весь набор'} · ${dec(row.quantity)} шт. · ${dec(row.roi,'%')}</small></p>${pace}
    <p>${sell?'Куплено':'Выкуп'} <b>${preciseMoney(sell?row.buy_price:row.lot.unit_price)}</b> / шт. · вложение <b>${preciseMoney(row.investment)}</b><br>
    ${row.preliminary?'Предварительный ориентир':'Ориентир продажи'} <b>${preciseMoney(row.target)}</b> / шт.<br>Прибыль за штуку <b>${preciseMoney(row.profit_unit)}</b> · комиссия ${dec(row.fee,'%')}${sell?'<br>Ваша цель '+preciseMoney(row.plan)+' / шт. · '+goal:''}</p>
    <p class="fine">${row.history_complete?'≈':'≥'} ${dec(row.activity)} сделок/сутки · ${dec(row.recent)} полученных сделок за 48 ч к загрузке истории.<br>Получено сопоставимых выкупов: ${dec(row.competition)}.<br>Лоты: ${esc(when(row.checked))} · история: ${esc(when(row.sales_checked))}</p>${warnings}
    <div class="history-actions"><button type="button" class="secondary" data-opportunity-analysis="${esc(row.item.id)}">Открыть разбор</button>${sell?`<button type="button" class="secondary" data-position-refresh="${esc(row.position_id)}" ${Boolean(state.market_refresh?.active)?'disabled':''}>Обновить рынок</button>`:''}</div></article>`;
}
function renderOpportunities(data){
  if(data.region!==state.region||data.direction!==marketDirection)return;
  const rows=data.items.filter(r=>Date.parse(r.expires_at)>Date.now());
  const key=JSON.stringify([data,rows.map(r=>r.position_id||opportunityKey(r,data.region)),marketShown,Boolean(state.market_refresh?.active),state.market_refresh,aiChoice]);
  if(key===marketRenderedKey)return;marketRenderedKey=key;
  const header=`<p class="fine">Подошло: ${rows.length} · оценено: ${data.stats.assessed} · отфильтровано: ${data.stats.filtered}${data.direction==='sell'?' · требуют обновления: '+data.unrated.length:''}. Показано ${Math.min(marketShown,rows.length)}.</p>`;
  const empty=data.direction==='sell'?'Подходящих партий для продажи пока нет':'Подходящих свежих покупок пока нет';
  $('opportunities-results').innerHTML=header+(rows.length?`<div class="market-grid">${rows.slice(0,marketShown).map(r=>selectionCard(r,data.direction,data.region)).join('')}</div>`:`<div class="empty"><h3>${empty}</h3><p>Проверьте пороги фильтров и свежесть сканов.${data.direction==='sell'?' В подборку входят только открытые покупки выбранного региона.':''}</p></div>`)+(rows.length>marketShown?'<button type="button" class="secondary" data-market-more>Показать ещё</button>':'')+
    (data.unrated.length?`<details class="selection-unrated"><summary>Обновить данные по моим запасам · ${data.unrated.length}</summary><div class="market-grid">${data.unrated.map(r=>`<article class="market-card">${itemName(r.item,'h3')}<p>${dec(r.quantity)} шт. · ${esc(r.reason)}</p><button type="button" class="secondary" data-position-refresh="${esc(r.position_id)}" ${Boolean(state.market_refresh?.active)?'disabled':''}>Обновить рынок</button></article>`).join('')}</div></details>`:'');
}
function renderSelectedMarket(){
  renderFeedControls();
  renderMarketRefresh();
  const cell=marketData[marketDirection],status=$('opportunities-status');
  if(!cell||cell.key!==selectionKey(marketDirection)){
    $('opportunities-results').innerHTML='<p class="fine">Загружаем подборку…</p>';marketRenderedKey='';
    status.textContent=marketErrors[marketDirection]||'';return;
  }
  renderOpportunities(cell.data);
  status.textContent=marketErrors[marketDirection]||`Регион ${state.region} · ${marketDirection==='buy'?'выгодные покупки':'продажи из моих запасов'} · по сохранённым сканам`;
}
async function loadMarketAssistant(useAI=false){
  if(!state)return;
  if(marketLoading){marketQueued=true;return;}
  marketLoading=true;marketLoadedAt=Date.now();marketKey=JSON.stringify([selectionKey('buy'),selectionKey(marketDirection),Boolean(state.market_refresh?.active),state.market_refresh?.revision,state.fast?.revision]);
  $('opportunities-ai').disabled=true;
  const region=state.region,directions=marketDirection==='sell'&&!$('opportunities-panel').hidden?['buy','sell']:['buy'];
  for(const direction of directions){
    const key=selectionKey(direction),payload={...marketPrefs[direction],mode:'trade-selection',direction,region,use_ai:useAI&&direction==='buy'};
    try{
      const configKey=JSON.stringify([region,marketPrefs.buy]);
      if(direction==='buy'&&configKey!==feedSettingsKey){await api('/api/feed-settings',{...marketPrefs.buy,region});feedSettingsKey=configKey;}
      if(payload.use_ai)$('opportunities-status').textContent='ИИ выбирает из первых 8 подходящих покупок…';
      const data=await api('/api/market-assistant',payload);
      if(region!==state.region||key!==selectionKey(direction))continue;
      marketData[direction]={key,data};marketErrors[direction]='';
      if(payload.use_ai){const selected=data.items.find(r=>r.ai_choice);aiChoice=selected?opportunityKey(selected,region):null;}
      if(direction==='buy'&&data.new_count)toast('Новые возможности покупки — '+data.new_count+'. Открой «Что смотреть сейчас».');
    }catch(error){if(region===state.region&&key===selectionKey(direction))marketErrors[direction]=error.message;}
  }
  marketLoading=false;$('opportunities-ai').disabled=false;renderSelectedMarket();
  if(marketQueued){marketQueued=false;refreshMarketAssistant(true);}
}
function refreshMarketAssistant(force=false){
  if(!state)return;
  const key=JSON.stringify([selectionKey('buy'),selectionKey(marketDirection),Boolean(state.market_refresh?.active),state.market_refresh?.revision,state.fast?.revision]);
  renderSelectedMarket();
  if(marketLoading){if(force||key!==marketKey)marketQueued=true;return;}
  if(force||key!==marketKey||Date.now()-marketLoadedAt>=15000)loadMarketAssistant();
}
function renderFeedControls(){
  const feed=state.fast;if(!feed)return;
  if(!marketPrefsHydrated){
    marketPrefsHydrated=true;
    if(!marketPrefsFromDisk&&feed.filters){
      for(const key of Object.keys(marketPrefs.buy)){
        const value=feed.filters[key];
        if(key==='categories')marketPrefs.buy[key]=value===null?null:Array.isArray(value)?[...value]:null;
        else if(key==='goal_only')marketPrefs.buy[key]=Boolean(value);
        else if(value!==undefined)marketPrefs.buy[key]=['query','order','quality'].includes(key)?String(value):wholeInput(value);
      }
      showMarketPrefs();
    }
  }
  $('feed-api-status').textContent=`Основной API: ${state.connected?'подключён':'не подключён'} · Второй API: ${state.secondary_connected?'подключён':'не подключён'} · запросов второго ключа: ${state.secondary_requests||0}${state.credential_error?' · '+state.credential_error:''}`;
  $('feed-start').disabled=feedActionPending;
  $('feed-start').textContent=feed.enabled?'Применить и продолжить':'Запустить поиск';$('feed-stop').disabled=feedActionPending||!feed.enabled;
  $('feed-status').textContent=`${feed.warning?feed.warning+' ':''}${!feed.enabled&&!feed.active?'Поиск покупок остановлен. Отслеживание и включённый буст запасов продолжают работать.':feed.message}${feed.enabled?' · проверок '+feed.checked+' · предметов '+feed.total+' · кругов '+feed.cycles:''}`;
  const categories=marketPrefs.buy.categories,groups=state.groups||[],key=JSON.stringify([groups.map(g=>[g.id,g.name]),categories]);
  if(key!==feedCategoryKey){feedCategoryKey=key;
    $('feed-categories-title').textContent=categories===null?'Категории поиска · все':'Категории поиска · выбрано '+categories.length;
    $('feed-category-options').innerHTML='<label class="check"><input type="checkbox" data-feed-all '+(categories===null?'checked':'')+'> Все категории</label>'+groups.map(g=>`<label class="check"><input type="checkbox" data-feed-category="${esc(g.id)}" ${categories===null||categories.includes(g.id)?'checked':''}> ${esc(g.name)}</label>`).join('');
  }
  if(feed.enabled&&feedEventCount!==null&&feed.new_count>feedEventCount)toast('Новые возможности покупки — '+(feed.new_count-feedEventCount)+'. Открой «Что смотреть сейчас».');
  feedEventCount=feed.new_count;
}
function renderBoost(){
  const boost=state?.boost;if(!boost)return;
  const check=state.boost_refresh||{active:false,rows:[]},rows=check.rows||[];
  $('boost-recheck').disabled=boostCheckPending||check.active||Boolean(state.market_refresh?.active)||!boost.alerts.length;
  $('boost-recheck').textContent=check.active?'Проверяем…':'Проверить актуальность';
  $('boost-recheck-stop').hidden=!check.active;
  $('boost-recheck-status').hidden=!rows.length;
  if(rows.length){
    const done=rows.filter(r=>['kept','removed','error'].includes(r.status)).length,current=rows.find(r=>r.status==='checking');
    $('boost-recheck-status').textContent=`${check.active?'Проверка буста':'Проверка буста завершена'} · проверено ${done}/${rows.length} · осталось ${rows.filter(r=>r.status==='kept').length} · убрано ${rows.filter(r=>r.status==='removed').length} · ошибок ${rows.filter(r=>r.status==='error').length}${rows.some(r=>r.status==='cancelled')?' · не проверено '+rows.filter(r=>r.status==='cancelled').length:''}${current?' · '+current.name:''}`;
  }
  const settingsKey=JSON.stringify([boost.enabled,boost.threshold]);
  if(settingsKey!==boostSettingsKey){boostSettingsKey=settingsKey;$('boost-threshold').value=wholeInput(boost.threshold);}
  $('boost-start').disabled=boostActionPending||boost.running;
  $('boost-stop').disabled=boostActionPending||!boost.enabled;
  $('boost-count').textContent=boost.alerts.length;
  $('boost-empty').hidden=Boolean(boost.alerts.length);
  $('boost-empty').textContent=boost.running?'Подходящих сигналов пока нет. Обход открытых покупок продолжается.':'Буст остановлен. Нажмите «Запустить буст», чтобы начать обход открытых покупок.';
  $('boost-status').textContent=(boost.warning?boost.warning+' ':'')+(boost.error||(!boost.running?'Проверка буста остановлена.':!state.secondary_connected?'Для проверки буста нужен второй ключ.':`Буст запасов включён · предметов ${boost.total} · свежая база продаж есть у ${boost.observed}${state.market_refresh?.active?' · ждём очереди после ручного обновления':''}. Звук — как у новых находок.`));
  const key=JSON.stringify(boost.alerts);
  if(key!==boostRenderedKey){boostRenderedKey=key;$('boost-results').innerHTML=[...boost.alerts].reverse().map(row=>`<article class="market-card boost-card">${itemName(row.item,'h3')}<p class="positive">Возможный буст · +${dec(row.growth,'%')}</p><p class="boost-price">Продажи ≈ ${money(row.baseline)}<br>Выкуп от ${money(row.price)}</p><p>${dec(row.sales_count)} сопоставимых продаж за ${dec(row.sales_window_hours)} ч. · цена за штуку<br>В открытых покупках ${dec(row.quantity)} шт.</p>${row.validation_error?'<p class="selection-warning">Актуальность не подтверждена: '+esc(row.validation_error)+' Показаны прежние данные.</p>':row.stale?'<p class="selection-warning">Давно не подтверждалось свежими данными: последняя проверка '+esc(when(row.checked_at||row.checked||row.time))+'. Нажми «Проверить актуальность».</p>':''}<p class="fine">${esc(row.region)} · сигнал ${esc(when(row.time))}${row.checked_at?'<br>Проверено: '+esc(when(row.checked_at)):''}<br>Предложения подорожали; продажи по новой цене не подтверждены. Сверяйте характеристики своей покупки.</p><button type="button" class="secondary" data-boost-analysis="${esc(row.item.id)}" data-boost-region="${esc(row.region)}">Анализ ↗</button></article>`).join('');}
  if(boostEventCount!==null&&boost.alert_count>boostEventCount)toast('Возможный буст предметов из твоих покупок — '+(boost.alert_count-boostEventCount)+'. Открой «Буст».');
  boostEventCount=boost.alert_count;
}
function setupMarketAssistant(){
  const boostAction=async(action)=>{
    if(boostActionPending)return;
    if(action==='start'&&!state.secondary_connected){$('credential-profile').value='secondary';$('credentials').showModal();return;}
    boostActionPending=true;renderBoost();
    try{await api('/api/boost-'+action,{});await poll();toast(action==='start'?'Обход покупок на буст запущен.':'Фоновый обход буста остановлен.');}
    catch(error){toast(error.message);}finally{boostActionPending=false;renderBoost();}
  };
  $('boost-start').onclick=()=>boostAction('start');
  $('boost-stop').onclick=()=>boostAction('stop');
  $('boost-recheck').onclick=async()=>{
    if(boostCheckPending)return;
    if(!state.secondary_connected){$('credential-profile').value='secondary';$('credentials').showModal();return;}
    boostCheckPending=true;renderBoost();
    try{await api('/api/boost-recheck',{});await poll();toast('Проверка показанных карточек буста запущена.');}
    catch(error){toast(error.message);}finally{boostCheckPending=false;renderBoost();}
  };
  $('boost-recheck-stop').onclick=async()=>{try{await api('/api/boost-recheck-stop',{});await poll();}catch(error){toast(error.message);}};
  $('boost-form').onsubmit=async event=>{event.preventDefault();$('boost-save').disabled=true;try{await api('/api/boost-settings',{threshold:$('boost-threshold').value});await poll();toast('Настройки буста сохранены.');}catch(error){toast(error.message);}finally{$('boost-save').disabled=false;}};
  $('boost-results').onclick=async event=>{const button=event.target.closest('[data-boost-analysis]');if(button)await openAnalysis(button.dataset.boostAnalysis,{region:button.dataset.boostRegion,refresh_if_stale:true});};
  try{
    const saved=JSON.parse(localStorage.getItem('aucowner.market-filters')||'{}');
    marketPrefsFromDisk=Boolean(saved.buy&&typeof saved.buy==='object');
    for(const direction of ['buy','sell'])for(const key of Object.keys(marketPrefs[direction])){
      const value=saved[direction]?.[key];
      if(key==='categories'&&(value===null||Array.isArray(value)))marketPrefs[direction][key]=value;
      else if(key==='goal_only'&&typeof value==='boolean')marketPrefs[direction][key]=value;
      else if(typeof value==='string'&&(['query','order','quality'].includes(key)||Number.isFinite(Number(value))))marketPrefs[direction][key]=['query','order','quality'].includes(key)?value:wholeInput(value);
    }
  }catch{}
  for(const direction of ['buy','sell']){if(!['profit','roi','activity','per_day'].includes(marketPrefs[direction].order))marketPrefs[direction].order='profit';if(!['any','strict'].includes(marketPrefs[direction].quality))marketPrefs[direction].quality='any';if(!['5','15'].includes(marketPrefs[direction].max_age))marketPrefs[direction].max_age='15';}
  showMarketPrefs();
  $('feed-start').onclick=async()=>{if(feedActionPending||!saveMarketPrefs())return;if(!state.secondary_connected){$('credential-profile').value='secondary';$('credentials').showModal();return;}feedActionPending=true;renderFeedControls();try{await api('/api/feed-start',{...marketPrefs.buy,region:state.region});await poll();}catch(error){toast(error.message);}finally{feedActionPending=false;renderFeedControls();}};
  $('feed-stop').onclick=async()=>{if(feedActionPending)return;feedActionPending=true;renderFeedControls();try{await api('/api/feed-stop',{});await poll();}catch(error){toast(error.message);}finally{feedActionPending=false;renderFeedControls();}};
  $('feed-category-options').onchange=event=>{
    const all=event.target.closest('[data-feed-all]');
    marketPrefs.buy.categories=all?(all.checked?null:[]):[...$('feed-category-options').querySelectorAll('[data-feed-category]:checked')].map(x=>x.dataset.feedCategory);
    if(saveMarketPrefs()){feedCategoryKey='';refreshMarketAssistant(true);}
  };
  $('market-refresh-shown').onclick=()=>{
    const cell=marketData[marketDirection];if(!cell||cell.key!==selectionKey(marketDirection))return;
    const ids=[...new Set(cell.data.items.filter(r=>Date.parse(r.expires_at)>Date.now()).slice(0,marketShown).map(r=>r.item.id))];
    if(ids.length)startMarketRefresh('shown',ids);
  };
  $('market-refresh-inventory').onclick=()=>startMarketRefresh('inventory');
  $('market-refresh-stop').onclick=async()=>{try{await api('/api/selection-refresh-stop',{});await poll();}catch(error){toast(error.message);}};
  $('opportunities-mode').onchange=event=>{saveMarketPrefs();marketDirection=event.target.value;marketShown=24;showMarketPrefs();refreshMarketAssistant(true);};
  for(const [id,kind] of [['opportunities-sound','opportunities'],['watch-sound','watch'],['boost-sound','opportunities']])$(id).addEventListener('change',async event=>{
    try{await api('/api/sound-settings',{[kind]:event.target.checked});}catch(error){toast(error.message);}await poll();
  });
  for(const id of ['sound-test','watch-sound-test','boost-sound-test'])$(id).addEventListener('click',async()=>{try{await api('/api/sound-test',{kind:id==='watch-sound-test'?'watch':'opportunities'});toast('Звук запущен. Проверь громкость Windows.');}catch(error){toast(error.message);}await poll();});
  $('opportunities-filters').onsubmit=event=>{event.preventDefault();if(saveMarketPrefs())refreshMarketAssistant(true);};
  for(const id of Object.values(marketFields))$(id).addEventListener('change',()=>{if(saveMarketPrefs())refreshMarketAssistant(true);});
  let timer;
  $('opportunities-query').addEventListener('input',()=>{clearTimeout(timer);timer=setTimeout(()=>{if(saveMarketPrefs())refreshMarketAssistant(true);},250);});
  $('opportunities-ai').onclick=()=>{if(saveMarketPrefs())loadMarketAssistant(true);};
  $('opportunities-results').onclick=async event=>{
    if(event.target.closest('[data-market-more]')){marketShown+=24;renderSelectedMarket();return;}
    const analysis=event.target.closest('[data-opportunity-analysis]');if(analysis){await openAnalysis(analysis.dataset.opportunityAnalysis);return;}
    const refresh=event.target.closest('[data-position-refresh]');if(!refresh)return;
    if(!state.secondary_connected){$('credential-profile').value='secondary';$('client-id').value=state.api_profiles?.secondary?.client_id||'';$('credentials').showModal();return;}
    refresh.disabled=true;
    try{const row=state.trades.open.find(r=>r.id===refresh.dataset.positionRefresh);if(!row)throw Error('Покупка уже закрыта.');await api('/api/selection-refresh',{scope:'shown',ids:[row.item.id],region:row.region});await poll();toast('Обновление рынка запущено.');}
    catch(error){refresh.disabled=false;toast(error.message);}
  };
}
