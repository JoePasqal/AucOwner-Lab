'use strict';
function calendarDayStart(key){return new Date(key+'T00:00:00').getTime();}
function nextCalendarDay(key,days=1){const d=new Date(key+'T12:00:00');d.setDate(d.getDate()+days);return localDayKey(d);}
function journalPeriodRange(period,rows,now=Date.now(),from='',to=''){
  const today=localDayKey(now);let first,last=today;
  if(period==='custom'){
    if(!validDayKey(from)||!validDayKey(to)||from>to||from>today)return {error:'Укажите корректные даты: начало не позже окончания и сегодняшнего дня.'};
    first=from;last=to<today?to:today;
  }else if(period==='all'){
    const days=rows.filter(r=>Date.parse(r.sold_at)<=now).map(journalDayKey).filter(k=>k&&k<=today).sort();
    first=days[0]||today;
  }else first=nextCalendarDay(today,1-Math.max(1,Number(period)||1));
  return {first,last,start:calendarDayStart(first),end:calendarDayStart(nextCalendarDay(last))};
}
function journalPeriodRows(rows,range,now=Date.now()){
  return range.error?[]:rows.filter(r=>{const key=journalDayKey(r),time=Date.parse(r.sold_at);return key&&Number.isFinite(time)&&time<=now&&key>=range.first&&key<=range.last;});
}
function emptyJournalTotals(){return {profit:0,revenue:0,spent:0,commission:0,units:0,count:0};}
function addJournalRow(total,row){
  for(const [key,field] of [['profit','profit'],['revenue','gross_sale'],['spent','spent'],['commission','commission']])total[key]+=Math.round(row.totals[field]*100);
  total.units+=row.quantity;total.count++;return total;
}
function journalTotals(rows){return rows.reduce(addJournalRow,emptyJournalTotals());}
function journalDailyBuckets(rows,range){
  if(range.error)return [];
  const byDay=new Map();for(const row of rows){const key=journalDayKey(row);if(!byDay.has(key))byDay.set(key,emptyJournalTotals());addJournalRow(byDay.get(key),row);}
  const buckets=[];
  for(let key=range.first;key<=range.last;key=nextCalendarDay(key))buckets.push({key,start:calendarDayStart(key),end:calendarDayStart(nextCalendarDay(key)),...(byDay.get(key)||emptyJournalTotals())});
  return buckets;
}
function journalItemLeaders(rows){
  const groups=new Map();
  for(const row of rows){
    const key=JSON.stringify([row.region,row.item.id]);
    if(!groups.has(key))groups.set(key,{item:row.item,region:row.region,...emptyJournalTotals()});
    addJournalRow(groups.get(key),row);
  }
  const items=[...groups.values()],byName=(a,b)=>a.item.name.localeCompare(b.item.name,'ru',{numeric:true,sensitivity:'base'})||a.region.localeCompare(b.region)||a.item.id.localeCompare(b.item.id);
  const profitable=items.filter(r=>r.profit>0);
  return {volume:[...items].sort((a,b)=>b.units-a.units||b.count-a.count||b.profit-a.profit||byName(a,b))[0]||null,
    total:[...profitable].sort((a,b)=>b.profit-a.profit||b.units-a.units||byName(a,b))[0]||null,
    unit:[...profitable].sort((a,b)=>b.profit/b.units-a.profit/a.units||b.profit-a.profit||byName(a,b))[0]||null};
}
function renderJournalLeaders(rows,scope,error=''){
  $('journal-leaders-scope').textContent=scope+' · все регионы, отдельно для каждого предмета и региона';
  const host=$('journal-leaders');
  if(error){host.innerHTML='<p class="negative">'+esc(error)+'</p>';return;}
  const leaders=journalItemLeaders(rows),labels={volume:'Самый продаваемый',total:'Больше всего прибыли',unit:'Максимальная прибыль за штуку'};
  host.innerHTML=Object.entries(labels).map(([key,label])=>{
    const row=leaders[key];
    if(!row)return `<article class="journal-leader empty-leader"><p class="journal-leader-label">${label}</p><p>${rows.length?'Прибыльных продаж за период нет':'За период нет продаж'}</p></article>`;
    const roi=row.spent?row.profit/row.spent*100:null;
    const value=key==='volume'?dec(row.units)+' шт.':signedMoney((key==='unit'?row.profit/row.units:row.profit)/100);
    const note=key==='volume'?'Количество проданных штук':key==='total'?'Суммарная чистая прибыль':'Средняя чистая прибыль за 1 шт.';
    return `<article class="journal-leader" data-journal-leader="${key}" data-leader-item="${esc(row.item.id)}" data-leader-region="${esc(row.region)}"><p class="journal-leader-label">${label}</p><div class="journal-leader-identity"><img loading="lazy" src="/image/${encodeURIComponent(row.item.id)}?realm=${encodeURIComponent(row.item.realm||(row.region==='RU'?'ru':'global'))}" alt="">${itemName(row.item,'h3')}</div><small>${esc(row.region)} · ${esc(row.item.id)}</small><strong class="journal-leader-value ${key==='volume'?'':row.profit>=0?'positive':'negative'}">${value}</strong><p class="fine">${note}</p><dl><div><dt>Продано</dt><dd>${dec(row.units)} шт. · ${dec(row.count)} сделок</dd></div><div><dt>Чистая прибыль</dt><dd>${signedMoney(row.profit/100)}</dd></div><div><dt>Прибыль за штуку</dt><dd>${signedMoney(row.profit/row.units/100)}</dd></div><div><dt>Доходность вложений</dt><dd>${tradeRoi(roi)}</dd></div></dl></article>`;
  }).join('');
  for(const img of host.querySelectorAll('img'))img.addEventListener('error',()=>{img.src='/item-placeholder.svg';},{once:true});
}
