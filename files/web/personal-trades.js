'use strict';
const personalPeriods=new Map();
let personalTradesKey='';
const personalExpanded=new Map();
function personalTradeStats(book,itemId,region,period='30',now=Date.now()){
  const matches=r=>r.item?.id===itemId&&r.region===region;
  const opened=(book?.open||[]).filter(matches);
  const history=(book?.history||[]).filter(matches);
  const sales=inHistoryRange(history,'sold_at',historyRange(period,history,'sold_at',now));
  const quantity=opened.reduce((s,r)=>s+r.quantity,0),sold=sales.reduce((s,r)=>s+r.quantity,0);
  const sum=(rows,field)=>rows.reduce((s,r)=>s+Math.round(r.totals[field]*100),0)/100;
  const invested=sum(opened,'spent'),revenue=sum(sales,'gross_sale');
  return {opened,sales,quantity,sold,invested,averageBuy:quantity?invested/quantity:null,
    averageSale:sold?revenue/sold:null,medianSale:weightedPriceMedian(sales,'sold_price'),
    profit:sum(sales,'profit'),historyCount:history.length};
}
function personalTradesShell(report){
  const key=report.region+':'+report.item.id,period=personalPeriods.get(key)||'30';
  return `<section class="report-block" id="personal-trades"><div class="section-line"><h3>МОИ СДЕЛКИ · ${esc(report.region)}</h3><label>Продажи за период<select id="personal-period"><option value="30" ${period==='30'?'selected':''}>Последние 30 дней</option><option value="90" ${period==='90'?'selected':''}>Последние 90 дней</option><option value="all" ${period==='all'?'selected':''}>Всё время</option></select></label></div><p class="fine">Из вашего журнала · все варианты этого предмета. Остаток — по всем открытым покупкам, независимо от периода продаж. Игровой инвентарь не проверяется.</p><div id="personal-trades-values"></div><div id="personal-trades-sales"></div></section>`;
}
function renderPersonalTrades(report,book){
  const host=$('personal-trades-values');if(!report||!book||!host)return;
  const identity=report.region+':'+report.item.id,period=personalPeriods.get(identity)||'30';
  const key=JSON.stringify([identity,period,book,Math.floor(Date.now()/60000)]);
  if(key===personalTradesKey&&host.childElementCount)return;personalTradesKey=key;
  if(book.error){host.innerHTML=`<p class="negative">${esc(book.error)} Личная статистика недоступна.</p>`;$('personal-trades-sales').innerHTML='';return;}
  const s=personalTradeStats(book,report.item.id,report.region,period);
  const metric=(label,value,note='')=>`<div class="metric"><span>${label}</span><strong>${value}</strong>${note?'<small>'+note+'</small>':''}</div>`;
  host.innerHTML=(book.error?`<p class="negative">${esc(book.error)}</p>`:'')+`<div class="metric-grid personal-grid">`+
    metric('На руках по журналу',dec(s.quantity)+' шт.',`${s.opened.length} открытых позиций · все даты`)+
    metric('Средняя цена покупки остатка',preciseMoney(s.averageBuy),'За единицу · с учётом количества')+
    metric('Вложено в остаток',preciseMoney(s.invested))+
    metric('Продано за период',dec(s.sold)+' шт.',`${s.sales.length} подтверждённых сделок`)+
    metric('Средняя цена продажи',preciseMoney(s.averageSale),'За единицу · до комиссии · с учётом количества')+
    metric('Медиана цены продажи',preciseMoney(s.medianSale),'За единицу · до комиссии · с учётом количества')+
    metric('Чистая прибыль за период',`<b class="${s.profit>=0?'positive':'negative'}">${signedMoney(s.profit)}</b>`,'После комиссии и стоимости покупки')+'</div>'+
    (!s.historyCount?'<p>Вы пока не продавали этот предмет.</p>':!s.sales.length?'<p>За выбранный период продаж этого предмета нет.</p>':'');
  const sales=$('personal-trades-sales');
  if(s.sales.length){sales.innerHTML=`<details class="personal-sales" ${personalExpanded.get(identity)?'open':''}><summary>Мои продажи за выбранный период</summary><div id="personal-sales-days"></div></details>`;sales.querySelector('details').ontoggle=event=>personalExpanded.set(identity,event.target.open);journalHistory($('personal-sales-days'),s.sales,'personal:'+identity);}
  else sales.innerHTML='';
  $('personal-period').onchange=event=>{personalPeriods.set(identity,event.target.value);renderPersonalTrades(state.report,state.trades);};
}
