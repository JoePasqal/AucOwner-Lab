'use strict';
let tradeGroupKey='', tradeBookKey='', tradeChoices=[], tradeChoiceRequest=0, tradeDraft=null, tradeDeleteID=null;
let tradeProfitKey = '';
let tradeCapitalKey='', tradeBalanceInputKey='', tradeBalanceSaving=false;

let tradeChartSelection=null,tradeChartScope='';
function tradeHistoryRows(book){
  const now=Date.now(),period=$('trade-profit-period').value;
  const range=journalPeriodRange(period,book.history,now,$('trade-profit-from').value,$('trade-profit-to').value);
  return {range,rows:journalPeriodRows(book.history,range,now)};
}
function renderTradeCapital(book, region){
  const capital=book.error?null:book.capital?.[region];
  const amount=capital?.balance??null;
  const key=JSON.stringify([region,capital,book.error]);
  if(key===tradeCapitalKey)return;
  tradeCapitalKey=key;
  const inputKey=JSON.stringify([region,amount]);
  const input=$('trade-balance-input');
  if(inputKey!==tradeBalanceInputKey){
    tradeBalanceInputKey=inputKey;
    input.value=amount===null?'':amount.toLocaleString('ru-RU');
  }
  input.disabled=Boolean(book.error)||tradeBalanceSaving;
  $('trade-balance-save').disabled=input.disabled;
  $('trade-balance-region').textContent=region;
  $('trade-capital-invested').textContent=preciseMoney(capital?.invested);
  $('trade-capital-at-cost').textContent=amount===null?'':'С остатками по себестоимости '+preciseMoney(capital.at_cost);
  $('trade-capital-potential').textContent=preciseMoney(capital?.potential);
  $('trade-capital-proceeds').textContent=capital?'После продажи остатков поступит '+preciseMoney(capital.proceeds)+' с учётом комиссии.':book.error||'';
}
function renderTradeProfit(book,force=false){
  if(!book||$('trade-history-panel').hidden)return;
  renderTradeCapital(book,state.region);
  const period=$('trade-profit-period').value,metric=$('trade-chart-metric').value;
  $('trade-profit-dates').hidden=period!=='custom';
  const {range,rows}=tradeHistoryRows(book),scope=JSON.stringify([period,range.first,range.last,range.error]);
  if(scope!==tradeChartScope){tradeChartScope=scope;tradeChartSelection=null;}
  const key=JSON.stringify([scope,metric,localDayKey(Date.now()),Math.floor(Date.now()/60000),book.history,book.error,tradeChartSelection]);
  if(!force&&key===tradeProfitKey)return;tradeProfitKey=key;
  const graph=$('trade-profit-chart');
  const list=tradeChartSelection?rows.filter(r=>journalDayKey(r)===tradeChartSelection.key):rows;
  const selected=tradeChartSelection?'Выбрано: '+dayCaption(tradeChartSelection.key):'Продажи за выбранный период';
  $('trade-selected-range').textContent=selected;$('trade-clear-selection').hidden=!tradeChartSelection;
  const periodCaption=range.error?'Период не выбран':dayCaption(range.first)+(range.first===range.last?'':' — '+dayCaption(range.last));
  const total=book.error||range.error?null:journalTotals(rows);
  const profit=$('trade-period-profit');
  profit.textContent=total?money(total.profit/100):'—';
  profit.classList.toggle('positive',total!==null&&total.profit>=0);
  profit.classList.toggle('negative',total!==null&&total.profit<0);
  $('trade-period-caption').textContent=total?periodCaption+' · '+dec(total.count)+' сделок':book.error||range.error;
  $('trade-all-time-profit').textContent=book.error?'':'За всё время '+money(book.summary.realized_profit)+' · '+dec(book.summary.sold_count)+' сделок';
  renderJournalLeaders(list,tradeChartSelection?selected:periodCaption,book.error||range.error);
  if(book.error||range.error){graph.innerHTML=`<p class="negative">${esc(book.error||range.error)}</p>`;$('trade-profit-total').textContent='';$('trade-history').innerHTML='';return;}
  journalHistory($('trade-history'),list,'journal');
  $('trade-profit-total').innerHTML=`Прибыль <strong class="${total.profit>=0?'positive':'negative'}">${signedMoney(total.profit/100)}</strong> · выручка ${preciseMoney(total.revenue/100)} · ${dec(total.count)} сделок / ${dec(total.units)} шт.`;
  if(!rows.length){graph.innerHTML='<p class="fine">За выбранный период продаж не записано.</p>';return;}
  const buckets=journalDailyBuckets(rows,range),n=buckets.length;
  let accumulated=0;
  const values=buckets.map(b=>{accumulated+=b.profit;return metric==='cumulative'?accumulated:metric==='revenue'?b.revenue:metric==='units'?b.units:metric==='deals'?b.count:b.profit;});
  const currency=!['units','deals'].includes(metric),suffix=metric==='deals'?' сделок':' шт.';
  const compact=v=>(currency?v/100:v).toLocaleString('ru-RU',{notation:'compact',maximumFractionDigits:0})+(currency?' ₽':metric==='deals'?'':' шт.');
  const width=Math.max(780,120+n*52),top=38,bottom=228,left=100,right=width-20,step=(right-left)/n;
  const rawHigh=Math.max(0,...values),rawLow=Math.min(0,...values),padding=(rawHigh-rawLow||1)*.12;
  const high=rawHigh+padding,low=rawLow<0?rawLow-padding:0,y=v=>bottom-(v-low)*(bottom-top)/(high-low),zero=y(0);
  const ticks=[...new Set([low,(low+high)/2,high,0])];
  const lines=ticks.map(v=>`<line x1="${left}" x2="${right}" y1="${y(v)}" y2="${y(v)}" class="${v===0?'trade-profit-zero':'trade-profit-gridline'}"/><text x="${left-10}" y="${y(v)}" text-anchor="end" dominant-baseline="middle">${esc(compact(v))}</text>`).join('');
  const fullDate=key=>new Date(key+'T12:00:00').toLocaleDateString('ru-RU',{day:'numeric',month:'long',year:'numeric'});
  const title=i=>`${fullDate(buckets[i].key)}${buckets[i].key===localDayKey(Date.now())?' · текущие неполные сутки':''} · прибыль ${signedMoney(buckets[i].profit/100)} · выручка ${preciseMoney(buckets[i].revenue/100)} · комиссия ${preciseMoney(buckets[i].commission/100)} · ${buckets[i].count} сделок / ${buckets[i].units} шт.${metric==='cumulative'?' · накоплено '+signedMoney(values[i]/100):''}`;
  const bars=buckets.map((b,i)=>{
    const value=values[i],x=left+i*step+step*.16,height=Math.max(3,Math.abs(y(value)-zero)),barTop=value<0?zero:zero-height;
    const common=`data-trade-bucket="${i}" data-trade-day="${b.key}" tabindex="0" role="button" aria-label="${esc(title(i)+'; показать сделки за этот день')}" aria-pressed="${tradeChartSelection?.key===b.key}"`;
    const tone=value===0?'trade-profit-flat':value>0?'trade-profit-gain':'trade-profit-loss';
    const shape=metric==='cumulative'?`<circle cx="${left+(i+.5)*step}" cy="${y(value)}" r="5" class="${tone}" ${common}><title>${esc(title(i))}</title></circle>`:`<rect x="${x}" y="${barTop}" width="${step*.68}" height="${height}" class="${tone}" ${common}><title>${esc(title(i))}</title></rect>`;
    const valueLabel=n<=31&&b.count?`<text class="trade-day-value" x="${left+(i+.5)*step}" y="${value<0?barTop+height+16:Math.max(16,barTop-8)}" text-anchor="middle">${esc(compact(value))}</text>`:'';
    const showDate=n<=31||i%Math.ceil(n/31)===0||i===n-1;
    const tick=showDate?`<text x="${left+(i+.5)*step}" y="269" text-anchor="middle">${esc(new Date(b.key+'T12:00:00').toLocaleDateString('ru-RU',{day:'2-digit',month:'2-digit'}))}</text>`:'';
    return shape+valueLabel+tick;
  }).join('');
  const path=metric==='cumulative'?`<path d="${values.map((v,i)=>(i?'L':'M')+(left+(i+.5)*step)+','+y(v)).join(' ')}" fill="none" stroke="#9ae1b5" stroke-width="2"/>`:'';
  const metricLabel=$('trade-chart-metric').selectedOptions[0].textContent;
  graph.innerHTML=`<div class="trade-daily-scroll"><svg viewBox="0 0 ${width} 290" role="group" aria-label="${esc(metricLabel)} по календарным дням"><text x="${left}" y="18">${esc(metricLabel)}${currency?' · ₽':suffix}</text>${lines}${path}${bars}</svg></div><p class="fine trade-chart-help">${fullDate(range.first)} — ${fullDate(range.last)} · ${n} календарных дней. Зелёный — положительный результат, розовый — убыток, серый — ноль. ${n>14?'График можно прокрутить по горизонтали. ':''}Наведите на день или выберите его клавишей Enter.</p><div id="trade-chart-tooltip" class="trade-day-detail" role="status"></div>`;
  graph.querySelector('svg').style.minWidth=width+'px';
  const hint=i=>{
    const b=buckets[i],roi=b.spent?b.profit/b.spent*100:null;
    $('trade-chart-tooltip').innerHTML=`<strong>${esc(fullDate(b.key))}${b.key===localDayKey(Date.now())?' · текущие неполные сутки':''}</strong><div class="trade-day-metrics"><span>Чистая прибыль<b class="${b.profit>=0?'positive':'negative'}">${signedMoney(b.profit/100)}</b></span><span>Выручка до комиссии<b>${preciseMoney(b.revenue/100)}</b></span><span>Закупка проданного<b>${preciseMoney(b.spent/100)}</b></span><span>Комиссия<b>${preciseMoney(b.commission/100)}</b></span><span>Продано<b>${dec(b.units)} шт. · ${dec(b.count)} сделок</b></span><span>Доходность<b>${tradeRoi(roi)}</b></span></div><p class="fine">Нажмите на день — карточки лидеров и список ниже покажут только его продажи.</p>`;
  };
  hint(tradeChartSelection?buckets.findIndex(b=>b.key===tradeChartSelection.key):n-1);
  const activate=event=>{const bar=event.target.closest('[data-trade-bucket]');if(!bar)return;const b=buckets[Number(bar.dataset.tradeBucket)];tradeChartSelection={key:b.key,start:b.start,end:b.end};renderTradeProfit(book,true);};
  graph.onclick=activate;graph.onkeydown=event=>{if((event.key==='Enter'||event.key===' ')&&event.target.closest('[data-trade-bucket]')){event.preventDefault();activate(event);}};
  const show=event=>{const bar=event.target.closest('[data-trade-bucket]');if(bar)hint(Number(bar.dataset.tradeBucket));};graph.onmouseover=show;graph.onfocusin=show;
}

function tradeRoi(value) {
  if (!Number.isFinite(value)) return '—';
  const rounded = Math.sign(value) * Math.round(Math.abs(value)) || 0;
  return (rounded > 0 ? '+' : '') + dec(rounded, '%');
}

function searchPurchases(rows,query){
  const normalize=v=>String(v).trim().toLocaleLowerCase('ru').replaceAll('ё','е');
  const needle=normalize(query);return rows.filter(r=>normalize(r.item.name+' '+r.item.id).includes(needle));
}

function orderedPurchases(rows, order) {
  const byName = (a,b) => a.item.name.localeCompare(b.item.name, 'ru', {numeric:true, sensitivity:'base'});
  const byDate = (a,b) => Date.parse(a.bought_at) - Date.parse(b.bought_at);
  return [...rows].sort((a,b) => {
    if (order === 'name-asc' || order === 'name-desc') {
      return (order === 'name-desc' ? -1 : 1) * byName(a,b) || byDate(b,a);
    }
    return (order === 'oldest' ? 1 : -1) * byDate(a,b) || byName(a,b);
  });
}

function purchaseCard(row) {
  const profitClass = row.totals.profit >= 0 ? 'positive' : 'negative';
  return `<article class="trade-card">
    <button class="trade-card-main" data-trade-edit="${esc(row.id)}">
      <img loading="lazy" src="/image/${encodeURIComponent(row.item.id)}" alt="">
      <span class="trade-card-identity">${itemName(row.item)}<small>${esc(row.region)} · ${dec(row.quantity)} шт.</small><small>Добавлено ${esc(when(row.bought_at))}</small></span>
      <span class="trade-card-prices">Куплено <b>${money(Number(row.buy_price))}</b> / шт.<br>План продажи <b>${money(Number(row.planned_price))}</b> / шт.</span>
      <span class="trade-card-outcome">
        <strong class="trade-profit ${profitClass}">${money(row.totals.profit)} <span class="trade-roi">${tradeRoi(row.totals.roi_pct)}</span></strong>
        <small>Плановая прибыль за всю позицию · комиссия ${dec(Number(row.fee),'%')}</small>
      </span>
    </button>
    <div class="trade-card-actions">
      <button class="secondary" data-trade-analysis="${esc(row.id)}">Анализ ↗</button>
      <button class="secondary" data-trade-clone="${esc(row.id)}">Клонировать</button>
      <button class="primary" data-trade-sold="${esc(row.id)}">Продано</button>
      <button class="danger" data-trade-delete="${esc(row.id)}">Удалить</button>
    </div>
  </article>`;
}

function renderTradeBook(book) {
  if(!book)return;
  renderTradeProfit(book);
  const groups=state.groups||[];
  const groupKey=JSON.stringify([state.region,groups.map(x=>[x.id,x.count])]);
  if(groupKey!==tradeGroupKey){
    tradeGroupKey=groupKey;
    const selectedGroup=$('trade-group').value;
    $('trade-group').innerHTML='<option value="">Выберите категорию…</option>'+groups.map(x=>`<option value="${esc(x.id)}">${esc(x.name)}</option>`).join('');
    $('trade-group').value=groups.some(x=>x.id===selectedGroup)?selectedGroup:'';
    loadTradeChoices();
  }
  const view=$('trade-view').value;
  const order=$('trade-sort').value;
  const query=$('trade-open-search').value.trim().toLocaleLowerCase('ru').replaceAll('ё','е');
  const filtered=searchPurchases(book.open,query);
  const key=JSON.stringify([book,view,order,query]);
  if(key===tradeBookKey)return;tradeBookKey=key;
  $('trade-error').textContent=book.error||'';$('trade-error').hidden=!book.error;
  const s=book.summary;
  $('trade-summary').innerHTML=`<div class="metric"><span>Вложено в открытые позиции</span><strong>${money(s.invested)}</strong><small>${s.open_count} позиций</small></div><div class="metric"><span>Плановая прибыль после комиссии</span><strong class="${s.planned_profit>=0?'positive':'negative'}">${money(s.planned_profit)}</strong><small>По указанным целям продажи</small></div>`;
  const purchases = $('trade-open');
  purchases.classList.toggle('trade-list', view === 'list');
  $('trade-open-count').textContent=`Показано ${filtered.length} из ${book.open.length} позиций`;
  purchases.innerHTML = filtered.length
    ? orderedPurchases(filtered, order).map(purchaseCard).join('')
    : query ? '<div class="empty wide-empty"><h3>Покупки не найдены</h3><p>Измените название или ID в поиске.</p></div>'
    : '<div class="empty wide-empty"><h3>Запишите первую покупку</h3><p>Выберите категорию и предмет выше, нажмите на плитку и укажите цены.</p></div>';
}

async function loadTradeChoices(){
  const request=++tradeChoiceRequest, group=$('trade-group').value;
  tradeChoices=[];
  if(!group){$('trade-choices').innerHTML='';return;}
  try{
    const result=await api('/api/trade-choices?group='+encodeURIComponent(group));
    if(request!==tradeChoiceRequest)return;
    tradeChoices=result.items||[];renderTradeChoices();
  }catch(error){if(request===tradeChoiceRequest)toast(error.message);}
}
function renderTradeChoices(){
  const query=$('trade-search').value.trim().toLocaleLowerCase('ru');
  const items=tradeChoices.filter(x=>(x.name+' '+x.id).toLocaleLowerCase('ru').includes(query));
  $('trade-choices').innerHTML=items.length?items.map(item=>`<button class="trade-choice" data-trade-item="${esc(item.id)}"><img loading="lazy" src="/image/${encodeURIComponent(item.id)}" alt="">${itemName(item)}</button>`).join(''):'<p class="muted">Нет подходящих подтверждённых предметов. При необходимости проверьте состав этой категории в каталоге.</p>';
}
function tradePayload(){
  return {quantity:Number($('trade-quantity').value),buy_price:$('trade-buy').value,planned_price:$('trade-plan').value,fee:$('trade-fee').value};
}
function tradePreview(){
  const p=tradePayload(), gross=Number(p.planned_price)*p.quantity, spent=Number(p.buy_price)*p.quantity;
  const profit=gross*(1-Number(p.fee)/100)-spent;
  const roi=spent>0 ? profit/spent*100 : null;
  const soldGross=Number($('trade-actual').value)*p.quantity;
  $('trade-preview').innerHTML=`План: вложено <b>${money(spent)}</b> · комиссия <b>${money(gross*Number(p.fee)/100)}</b> · прибыль <b class="${profit>=0?'positive':'negative'}">${money(profit)} · ${tradeRoi(roi)}</b> за ${dec(p.quantity)} шт.`;
  if(tradeDraft?.mode==='sold')$('trade-preview').innerHTML+=`<br>По фактической цене: прибыль <b>${money(soldGross*(1-Number(p.fee)/100)-spent)}</b>.`;
}
function openTradeDialog(row, mode='edit', item=null, context={}){
  const region=row?.region||context.region||state.region;
  const report=state.report?.region===region&&state.report?.item.id===item?.id?state.report:null;
  const defaults=row||{quantity:1,buy_price:report?.current_assessment?.current_price??'',planned_price:report?.trade_plan?.target??'',fee:report?.settings?.fee??$('fee').value??5};
  tradeDraft={id:row?.id,item:row?.item||item,region,mode:row?mode:'create',origin:context.origin||'journal'};
  $('trade-dialog-title').textContent=tradeDraft.item.name;
  $('trade-dialog-title').className='item-name '+rankClass(tradeDraft.item);
  $('trade-quantity').value=wholeInput(defaults.quantity);$('trade-buy').value=wholeInput(defaults.buy_price);$('trade-plan').value=wholeInput(defaults.planned_price);$('trade-fee').value=wholeInput(defaults.fee);
  $('trade-actual').value='';$('trade-actual-field').hidden=mode!=='sold';$('trade-actual').required=mode==='sold';
  $('trade-save').textContent=mode==='sold'?'Записать продажу':row?'Сохранить':'Добавить покупку';
  $('trade-dialog').showModal();tradePreview();
  if(mode==='sold')$('trade-actual').focus();
}
function setupTrades(){
  $('trade-open-search').addEventListener('input',()=>renderTradeBook(state?.trades));
  $('trade-balance-form').addEventListener('submit',async event=>{
    event.preventDefault();
    if(tradeBalanceSaving||!state?.trades||state.trades.error)return;
    const input=$('trade-balance-input'),button=$('trade-balance-save');
    const digits=input.value.replace(/\s/g,'');
    if(!/^\d*$/.test(digits)||Number(digits)>1e15){toast('Введи целую сумму от 0 до 1 000 000 000 000 000 ₽.');return;}
    const region=state.region;
    tradeBalanceSaving=true;
    input.disabled=button.disabled=true;
    try{
      await api('/api/trade-balance',{region,balance:digits?Number(digits):null});
      await poll();
      toast(digits?'Баланс '+region+' сохранён.':'Баланс '+region+' очищен.');
    }catch(error){toast(error.message);}
    finally{
      tradeBalanceSaving=false;
      input.disabled=button.disabled=Boolean(state?.trades?.error);
    }
  });
  for(const id of ['trade-profit-period','trade-chart-metric','trade-profit-from','trade-profit-to'])$(id).addEventListener('change',()=>renderTradeProfit(state?.trades,true));
  $('trade-clear-selection').onclick=()=>{tradeChartSelection=null;renderTradeProfit(state?.trades,true);};
  for (const [id, choices] of [
    ['trade-view', ['tiles','list']],
    ['trade-sort', ['newest','oldest','name-asc','name-desc']]
  ]) {
    const select = $(id);
    const key = 'aucowner.' + id;
    select.value = choices[0];
    try {
      const saved = localStorage.getItem(key);
      if (choices.includes(saved)) select.value = saved;
    } catch {}
    select.addEventListener('change', () => {
      try { localStorage.setItem(key, select.value); } catch {}
      renderTradeBook(state?.trades);
    });
  }

  $('trade-delete-cancel').addEventListener('click',()=>{$('trade-delete-dialog').close();tradeDeleteID=null;});
  $('trade-delete-dialog').addEventListener('close',()=>{tradeDeleteID=null;});
  $('trade-delete-confirm').addEventListener('click',async()=>{
    if(!tradeDeleteID)return;
    const id=tradeDeleteID;$('trade-delete-confirm').disabled=true;
    try{await api('/api/trade-delete',{id,confirmed:true});$('trade-delete-dialog').close();tradeDeleteID=null;await poll();toast('Покупка удалена из учёта.');}
    catch(error){toast(error.message);}finally{$('trade-delete-confirm').disabled=false;}
  });
  $('trade-group').addEventListener('change',loadTradeChoices);
  $('trade-search').addEventListener('input',renderTradeChoices);
  $('trade-choices').addEventListener('click',event=>{const b=event.target.closest('[data-trade-item]');if(!b)return;const item=tradeChoices.find(x=>x.id===b.dataset.tradeItem);if(item)openTradeDialog(null,'create',item);});
  $('trade-close').addEventListener('click',()=>$('trade-dialog').close());
  for(const id of ['trade-buy','trade-plan','trade-fee','trade-quantity','trade-actual'])$(id).addEventListener('input',tradePreview);
  $('trade-open').addEventListener('click',async event=>{
    const b=event.target.closest('[data-trade-analysis],[data-trade-edit],[data-trade-clone],[data-trade-sold],[data-trade-delete]');if(!b)return;
    const id=b.dataset.tradeAnalysis||b.dataset.tradeEdit||b.dataset.tradeClone||b.dataset.tradeSold||b.dataset.tradeDelete;
    const row=state.trades.open.find(x=>x.id===id);if(!row)return;
    if(b.dataset.tradeAnalysis){await openAnalysis(row.item.id,{region:row.region,purchase_id:row.id});return;}
    if(b.dataset.tradeDelete){
      tradeDeleteID=id;
      $('trade-delete-name').textContent=row.item.name+' · '+row.quantity+' шт. · '+row.region;
      $('trade-delete-dialog').showModal();return;
    }
    if(b.dataset.tradeClone){b.disabled=true;try{await api('/api/trade-clone',{id});await poll();toast('Создана отдельная копия покупки.');}catch(error){toast(error.message);b.disabled=false;}return;}
    openTradeDialog(row,b.dataset.tradeSold?'sold':'edit');
  });
  $('trade-form').addEventListener('submit',async event=>{
    event.preventDefault();if(!tradeDraft)return;
    $('trade-save').disabled=true;
    try{
      const p={...tradePayload(),id:tradeDraft.id};
      let saleResult;
      if(tradeDraft.mode==='sold'){p.sold_price=$('trade-actual').value;Object.assign(p,clockSettings());saleResult=await api('/api/trade-sell',p);}
      else if(tradeDraft.mode==='create')await api('/api/trade-create',{...p,item_id:tradeDraft.item.id,region:tradeDraft.region,source:tradeDraft.origin});
      else await api('/api/trade-update',p);
      const sold=tradeDraft.mode==='sold',fromReport=tradeDraft.mode==='create'&&tradeDraft.origin==='report';$('trade-dialog').close();tradeDraft=null;await poll();
      if(fromReport){$('trade-open-search').value='';tradeBookKey='';renderTradeBook(state.trades);tab('trades');}
      toast(sold ? 'Продажа записана в историю. В открытых покупках осталось '+dec(saleResult.remaining)+' шт.' : 'Покупка сохранена.');
    }catch(error){toast(error.message);}finally{$('trade-save').disabled=false;}
  });
}
