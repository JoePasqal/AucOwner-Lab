'use strict';
const historyOpenDays = new Map();
const preciseMoney = value => Number.isFinite(value) ? wholeNumber(value).toLocaleString('ru-RU',{maximumFractionDigits:0})+' ₽' : '—';
const signedMoney = value => Number.isFinite(value) ? wholeNumber(value).toLocaleString('ru-RU',{maximumFractionDigits:0,signDisplay:'exceptZero'})+' ₽' : '—';
function medianValue(values){
  const v=values.filter(Number.isFinite).sort((a,b)=>a-b),m=Math.floor(v.length/2);
  return v.length?(v.length%2?v[m]:(v[m-1]+v[m])/2):null;
}
function weightedPriceMedian(rows,field){
  const values=rows.filter(r=>Number.isFinite(Number(r[field]))&&Number.isInteger(r.quantity)&&r.quantity>0)
    .map(r=>({price:Number(r[field]),weight:r.quantity})).sort((a,b)=>a.price-b.price);
  const total=values.reduce((s,r)=>s+r.weight,0);
  if(!total)return null;
  const a=Math.floor((total-1)/2),b=Math.floor(total/2);let seen=0,lo=null,hi=null;
  for(const r of values){seen+=r.weight;if(lo===null&&seen>a)lo=r.price;if(seen>b){hi=r.price;break;}}
  return (lo+hi)/2;
}
function localDayKey(value){
  const d=new Date(value);if(!Number.isFinite(d.getTime()))return null;
  return `${d.getFullYear()}-${String(d.getMonth()+1).padStart(2,'0')}-${String(d.getDate()).padStart(2,'0')}`;
}
function validDayKey(key){
  return typeof key==='string'&&/^\d{4}-\d{2}-\d{2}$/.test(key)&&localDayKey(key+'T12:00:00')===key;
}
function journalDayKey(row){return validDayKey(row.sold_day)?row.sold_day:localDayKey(row.sold_at);}
function journalSaleTime(row){
  if(validDayKey(row.sold_day)&&Number.isInteger(row.sold_utc_offset_minutes)){
    const d=new Date(Date.parse(row.sold_at)+row.sold_utc_offset_minutes*60000),pad=n=>String(n).padStart(2,'0');
    return new Date(row.sold_day+'T12:00:00').toLocaleDateString('ru-RU')+' '+pad(d.getUTCHours())+':'+pad(d.getUTCMinutes())+':'+pad(d.getUTCSeconds());
  }
  return when(row.sold_at);
}
function dayCaption(key){
  const now=new Date(),yesterday=new Date(now);yesterday.setDate(now.getDate()-1);
  const prefix=key===localDayKey(now)?'Сегодня · ':key===localDayKey(yesterday)?'Вчера · ':'';
  return prefix+new Date(key+'T12:00:00').toLocaleDateString('ru-RU');
}
function historyRange(period,rows,field,now=Date.now(),from='',to=''){
  if(period==='custom'){
    const start=Date.parse(from+'T00:00:00'),last=new Date(to+'T00:00:00');last.setDate(last.getDate()+1);
    const end=Math.min(last.getTime(),now+1);
    if(!Number.isFinite(start)||!Number.isFinite(end)||start>=end)return {error:'Укажите корректные даты: начало не позже окончания.'};
    return {start,end};
  }
  if(period==='all'){
    const times=rows.map(r=>Date.parse(r[field])).filter(t=>Number.isFinite(t)&&t<=now);
    return {start:times.length?times.reduce((a,b)=>Math.min(a,b),Infinity):now-86400000,end:now+1};
  }
  return {start:now-Number(period)*86400000,end:now+1};
}
function inHistoryRange(rows,field,range){return range.error?[]:rows.filter(r=>{const t=Date.parse(r[field]);return Number.isFinite(t)&&t>=range.start&&t<range.end;});}
function groupedHistory(host,rows,config){
  if(!host)return;
  let opened=historyOpenDays.get(config.key);if(!opened){opened=new Set();historyOpenDays.set(config.key,opened);}
  const groups=new Map();
  for(const row of rows){const key=config.dayKey?config.dayKey(row):localDayKey(row[config.field]);if(!key)continue;if(!groups.has(key))groups.set(key,[]);groups.get(key).push(row);}
  const ordered=[...groups].sort(([a],[b])=>b.localeCompare(a));
  host.innerHTML=rows.length?`<div class="history-actions"><button class="secondary" data-history-all="open">Развернуть всё</button><button class="secondary" data-history-all="close">Свернуть всё</button><small>${config.dayKey?'День продажи фиксируется при подтверждении; для старых записей — часовой пояс компьютера':'Даты и время — по часовому поясу компьютера'}</small></div>`+ordered.map(([key,items])=>`<details class="history-day" data-history-day="${key}" ${opened.has(key)?'open':''}><summary>${esc(dayCaption(key))} · ${config.summary(items)}</summary><div class="history-day-body"></div></details>`).join(''):`<p class="fine">${esc(config.empty||'За выбранный период записей нет.')}</p>`;
  for(const detail of host.querySelectorAll('[data-history-day]')){
    const key=detail.dataset.historyDay,items=groups.get(key).sort((a,b)=>Date.parse(b[config.field])-Date.parse(a[config.field]));
    let count=0;
    const render=()=>{count=Math.min(items.length,count+100);detail.querySelector('.history-day-body').innerHTML=table(config.headers,items.slice(0,count).map(config.row))+(count<items.length?`<button class="secondary" data-history-more>Показать ещё (${items.length-count})</button>`:'');};
    detail.addEventListener('toggle',()=>{if(detail.open){opened.add(key);if(!count)render();}else opened.delete(key);});
    detail.querySelector('.history-day-body').onclick=event=>{if(event.target.closest('[data-history-more]'))render();};
    if(detail.open)render();
  }
  host.onclick=event=>{const b=event.target.closest('[data-history-all]');if(!b)return;for(const d of host.querySelectorAll('[data-history-day]'))d.open=b.dataset.historyAll==='open';};
}
function journalHistory(host,rows,key){
  groupedHistory(host,rows,{key,field:'sold_at',dayKey:journalDayKey,empty:'За выбранный период подтверждённых продаж нет.',
    summary:items=>`${dec(items.length)} сделок / ${dec(items.reduce((s,r)=>s+r.quantity,0))} шт. · прибыль <b class="${items.reduce((s,r)=>s+r.totals.profit,0)>=0?'positive':'negative'}">${signedMoney(items.reduce((s,r)=>s+Math.round(r.totals.profit*100),0)/100)}</b>`,
    headers:['Предмет / регион','Количество','Куплено / шт.','Продано / шт.','Комиссия','Чистая прибыль','Дата покупки / продажи'],
    row:r=>[itemName(r.item)+'<br><small>'+esc(r.region)+'</small>',dec(r.quantity),preciseMoney(Number(r.buy_price)),preciseMoney(Number(r.sold_price)),preciseMoney(r.totals.commission),`<b class="${r.totals.profit>=0?'positive':'negative'}">${signedMoney(r.totals.profit)}</b>`,esc(when(r.bought_at))+'<br>'+esc(journalSaleTime(r))]});
}
