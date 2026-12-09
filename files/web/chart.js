'use strict';

function chartSeries(report) {
  const valid=p=>Number.isFinite(p.t)&&Number.isFinite(p.price)&&p.price>0;
  const sales=(report.chart_sales||[]).map(s=>({kind:'sale',t:Date.parse(s.time),price:s.price,amount:s.amount,time:s.time})).filter(valid);
  const daily=(report.daily||[]).map(d=>({kind:'daily',t:Date.parse(d.date+'T00:00:00Z'),price:d.price,date:d.date,sales:d.sales})).filter(valid);
  const intraday=(report.intraday||[]).map(d=>({kind:'bucket',t:Date.parse(d.time),price:d.price,sales:d.sales})).filter(valid);
  const models=[];
  for(const method of report.methods||[]){
    if(method.error)continue;
    const last=Date.parse(method.last_day+'T00:00:00Z');
    const points=(method.forecast?.point||[]).map((price,i)=>({kind:'forecast',t:last+(i+1)*86400000,price,name:method.name||method.method,method:method.method})).filter(valid);
    models.push({method:method.method,points});
  }
  return {sales,daily,intraday,models};
}
function chartHistoryMedian(report){
  const meta=report.chart_meta||{};
  if(Number.isFinite(meta.median)&&meta.median>0&&meta.total>0){
    return {price:meta.median,records:meta.total,sampleOnly:false};
  }
  const prices=(report.chart_sales||[]).filter(s=>Number.isFinite(Date.parse(s.time))&&Number.isFinite(s.price)&&s.price>0)
    .map(s=>s.price).sort((a,b)=>a-b);
  if(!prices.length)return null;
  const mid=Math.floor(prices.length/2);
  const price=prices.length%2?prices[mid]:(prices[mid-1]+prices[mid])/2;
  return {price,records:prices.length,sampleOnly:!!meta.sampled};
}
function nearestChartPoint(points,x,y,radius=14){
  let best=null, distance=radius*radius;
  points.forEach((point,index)=>{
    const d=(point.x-x)**2+(point.y-y)**2;
    if(d<distance || (d===distance&&point.kind==='sale')){best={point,index};distance=d;}
  });
  return best;
}
function chartPointText(point){
  if(point.kind==='sale'){
    const time=new Date(point.t).toLocaleString('ru-RU',{year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'});
    return `<b>Продажа · ${esc(time)}</b><strong>${money(point.price)} / шт.</strong><span>${dec(point.amount)} шт. · весь лот ${money(point.price*point.amount)}</span><small>Время записи API · часовой пояс компьютера</small>`;
  }
  if(point.kind==='bucket')return `<b>Часовая медиана · ${esc(new Date(point.t).toLocaleString('ru-RU'))}</b><strong>${money(point.price)} / шт.</strong><span>${point.sales} полученных сделок за час</span><small>По загруженной части истории</small>`;
  const date=new Date(point.t).toISOString().slice(0,10);
  if(point.kind==='daily')return `<b>Дневная медиана · ${esc(date)} UTC</b><strong>${money(point.price)} / шт.</strong><span>${point.sales??'—'} сделок за день</span><small>Обобщение продаж за день</small>`;
  return `<b>Прогноз · ${esc(date)} UTC</b><strong>≈ ${money(point.price)} / шт.</strong><span>${esc(point.name)}</span><small>Расчёт модели · будущая цена неизвестна</small>`;
}
const marketHistoryCache=new Map(),marketChartStates=new Map();
function marketHistoryKey(report){return [report.region,report.item.id,report.analyzed,report.sales_token||'legacy'].join(':');}
function marketChartState(report){
  const key=report.region+':'+report.item.id;
  if(!marketChartStates.has(key)){
    marketChartStates.set(key,{range:null,period:'all',mode:'select',forecasts:true});
    if(marketChartStates.size>5)marketChartStates.delete(marketChartStates.keys().next().value);
  }
  return marketChartStates.get(key);
}
function marketHistoryRows(report){return marketHistoryCache.get(marketHistoryKey(report))?.rows||report.chart_sales||[];}
async function loadMarketHistory(report,retry=false){
  const key=marketHistoryKey(report);
  if(!report.sales_token||(!retry&&marketHistoryCache.has(key)))return;
  const cell={loading:true};marketHistoryCache.set(key,cell);
  if(marketHistoryCache.size>5)marketHistoryCache.delete(marketHistoryCache.keys().next().value);
  try{
    const result=await api('/api/report-sales?'+new URLSearchParams({region:report.region,id:report.item.id,token:report.sales_token}));
    cell.rows=result.rows.filter(r=>Number.isFinite(Date.parse(r.time))&&Number.isFinite(r.price)&&r.price>0&&Number.isFinite(r.amount)&&r.amount>0).sort((a,b)=>Date.parse(a.time)-Date.parse(b.time));
  }catch(error){cell.error=error.message;}
  finally{cell.loading=false;if(state?.report&&marketHistoryKey(state.report)===key)drawChart(state.report);}
}
function chartControls(report){
  const value=marketChartState(report);
  return `<div class="chart-controls history-actions"><label>Период<select id="market-chart-period"><option value="all">Вся история и прогноз</option><option value="1">Последние 24 часа</option><option value="2">Последние 48 часов</option><option value="7">Последние 7 дней</option><option value="30">Последние 30 дней</option><option value="custom">Свои даты</option><option value="window">Выделенный участок</option></select></label><button class="secondary" id="chart-zoom-in" aria-label="Приблизить график">＋</button><button class="secondary" id="chart-zoom-out" aria-label="Отдалить график">−</button><button class="secondary" id="chart-reset">Сбросить масштаб</button><button class="secondary" id="chart-drag-mode">${value.mode==='select'?'Мышь: выделение':'Мышь: перемещение'}</button><label class="check"><input id="chart-forecasts" type="checkbox" ${value.forecasts?'checked':''}> Прогнозы</label></div><div class="history-actions" id="market-chart-dates" hidden><label>С даты<input type="date" id="market-chart-from" value="${esc(value.from||'')}"></label><label>По дату<input type="date" id="market-chart-to" value="${esc(value.to||'')}"></label><button class="secondary" id="market-chart-apply">Показать</button></div>`;
}
function sampleChartRows(rows,limit=3000){
  if(rows.length<=limit)return rows;
  const indices=new Set([0,rows.length-1]);let low=0,high=0;
  for(let i=1;i<rows.length;i++){if(rows[i].price<rows[low].price)low=i;if(rows[i].price>rows[high].price)high=i;}
  indices.add(low);indices.add(high);
  for(let j=0;j<limit-4;j++)indices.add(Math.round(j*(rows.length-1)/(limit-5)));
  return [...indices].sort((a,b)=>a-b).map(i=>rows[i]);
}
function renderMarketHistory(report,range){
  const host=$('market-sales-days');if(!host)return;
  const rows=marketHistoryRows(report),chosen=range?rows.filter(r=>{const t=Date.parse(r.time);return t>=range.start&&t<=range.end;}):rows;
  const cell=marketHistoryCache.get(marketHistoryKey(report));
  const partialDisplay=!cell?.rows&&Boolean(report.chart_meta?.sampled);
  const prices=chosen.map(r=>r.price),median=!range&&!cell?.rows?chartHistoryMedian(report)?.price:medianValue(prices);
  $('market-range-stats').innerHTML=`${range?esc(when(range.start))+' — '+esc(when(range.end)):'Весь полученный период'} · <b>${dec(chosen.length)} ${partialDisplay?'показанных ':''}сделок / ${dec(chosen.reduce((s,r)=>s+r.amount,0))} шт.</b> · ${partialDisplay&&range?'медиана показанных':'медиана'} <b>${preciseMoney(median)} / шт.</b>`+(cell?.loading?' · загружается полный список…':'')+(cell?.error?`<br><span class="negative">${esc(cell.error)}</span> <button class="secondary" id="market-history-retry">Повторить</button>`:'')+(partialDisplay?'<br>Пока доступна сокращённая выборка точек. Для полного списка старого отчёта обновите разбор.':'')+'<br>Полученная часть рыночной истории; полнота всего рынка не гарантируется.';
  if($('market-history-retry'))$('market-history-retry').onclick=()=>loadMarketHistory(report,true);
  groupedHistory(host,chosen,{key:'market:'+report.region+':'+report.item.id,field:'time',empty:'На выбранном участке полученных продаж нет.',
    summary:items=>`${dec(items.length)} продаж / ${dec(items.reduce((s,r)=>s+r.amount,0))} шт. · медиана ${preciseMoney(medianValue(items.map(r=>r.price)))} / шт.`,
    headers:['Дата и время записи API','Цена за единицу','Количество','Стоимость лота'],row:r=>[esc(when(r.time)),preciseMoney(r.price),dec(r.amount),preciseMoney(r.price*r.amount)]});
}
function drawChart(report){
  const canvas=$('price-chart'),tip=$('chart-tooltip');
  if(!canvas||!canvas.clientWidth||!tip)return;
  const view=marketChartState(report),allSales=marketHistoryRows(report);
  const series=chartSeries(report),observed=report.series_days<2?series.intraday:series.daily;
  const models=view.forecasts?series.models:[];
  const all=[...series.sales,...observed,...models.flatMap(m=>m.points)];
  const domainTimes=all.map(p=>p.t);
  let domainStart=domainTimes.length?Math.min(...domainTimes):Date.now()-86400000,domainEnd=domainTimes.length?Math.max(...domainTimes):Date.now();
  if(allSales.length){domainStart=Math.min(domainStart,Date.parse(allSales[0].time));domainEnd=Math.max(domainEnd,Date.parse(allSales[allSales.length-1].time));}
  if(domainEnd-domainStart<60000){domainStart-=30000;domainEnd+=30000;}
  const clampRange=(start,end)=>{
    let span=Math.max(Math.min(60000,domainEnd-domainStart),Math.min(domainEnd-domainStart,end-start));
    start=Math.max(domainStart,Math.min(start,domainEnd-span));return {start,end:start+span};
  };
  if(['1','2','7','30'].includes(view.period))view.range={start:Date.parse(report.downloaded)-Number(view.period)*86400000,end:Date.parse(report.downloaded)};
  if(view.range&&view.period==='window')view.range=clampRange(view.range.start,view.range.end);
  const range=view.range||{start:domainStart,end:domainEnd};
  const selected=allSales.filter(r=>{const t=Date.parse(r.time);return t>=range.start&&t<=range.end;});
  const sales=sampleChartRows(selected).map(r=>({kind:'sale',t:Date.parse(r.time),price:r.price,amount:r.amount,time:r.time}));
  const within=p=>p.t>=range.start&&p.t<=range.end;
  const visibleObserved=observed.filter(within),visibleModels=models.map(m=>({...m,points:m.points.filter(within)}));
  const raw=[...sales,...visibleObserved,...visibleModels.flatMap(m=>m.points)];
  const width=canvas.clientWidth,height=340,ratio=window.devicePixelRatio||1;
  canvas.width=width*ratio;canvas.height=height*ratio;
  const ctx=canvas.getContext('2d');ctx.scale(ratio,ratio);
  const left=Math.min(110,width*.24),right=18,top=20,bottom=36,day=86400000;
  const values=raw.map(p=>p.price),min=values.length?Math.min(...values)*.94:0,max=values.length?Math.max(...values)*1.06:1;
  const x=t=>left+(t-range.start)/(range.end-range.start)*(width-left-right),y=p=>top+(max-p)/Math.max(1,max-min)*(height-top-bottom);
  const timeAt=px=>range.start+Math.max(0,Math.min(1,(px-left)/(width-left-right)))*(range.end-range.start);
  const points=raw.map(p=>({...p,x:x(p.t),y:y(p.price)}));
  const historyMedian=view.range?medianValue(selected.map(r=>r.price)):chartHistoryMedian(report)?.price;
  let active=null,drag=null;
  tip.hidden=true;
  function line(data,color,dashed=false,gap=day*1.1){
    ctx.strokeStyle=color;ctx.lineWidth=2;ctx.setLineDash(dashed?[6,4]:[]);ctx.beginPath();let previous=null;
    for(const p of data){if(previous===null||p.t-previous>gap)ctx.moveTo(x(p.t),y(p.price));else ctx.lineTo(x(p.t),y(p.price));previous=p.t;}
    ctx.stroke();ctx.setLineDash([]);
  }
  function paint(){
    ctx.clearRect(0,0,width,height);ctx.font='12px Segoe UI';ctx.lineWidth=1;
    if(!raw.length){ctx.fillStyle='#b0c2d5';ctx.fillText('На этом участке полученных точек нет',left,70);}
    else for(let i=0;i<5;i++){
      const price=min+(max-min)*i/4;ctx.strokeStyle='#293b4f';ctx.beginPath();ctx.moveTo(left,y(price));ctx.lineTo(width-right,y(price));ctx.stroke();
      ctx.fillStyle='#a0b4cb';ctx.fillText(Math.round(price).toLocaleString('ru-RU'),3,y(price)+4);
    }
    ctx.fillStyle='#8be1b4';ctx.globalAlpha=.55;
    for(const p of sales){ctx.beginPath();ctx.arc(x(p.t),y(p.price),2.7,0,Math.PI*2);ctx.fill();}
    ctx.globalAlpha=1;line(visibleObserved,'#abebc8',false,report.series_days<2?3600000*1.1:day*1.1);
    for(const m of visibleModels)line(m.points,m.method==='stats'?'#89b5ed':'#c5a0ff',true);
    if(historyMedian!=null&&sales.length){
      const level=y(historyMedian);ctx.strokeStyle='#ffcc7a';ctx.lineWidth=2;ctx.setLineDash([5,4]);ctx.beginPath();ctx.moveTo(x(sales[0].t),level);ctx.lineTo(x(sales[sales.length-1].t),level);ctx.stroke();ctx.setLineDash([]);
    }
    const label=t=>range.end-range.start<3*day?new Date(t).toLocaleString('ru-RU',{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'}):new Date(t).toLocaleDateString('ru-RU');
    ctx.fillStyle='#a0b4cb';ctx.fillText(label(range.start),left,height-8);ctx.textAlign='right';ctx.fillText(label(range.end),width-right,height-8);ctx.textAlign='left';
    if(active!==null&&points[active]){const p=points[active];ctx.strokeStyle='#dcefff';ctx.lineWidth=2;ctx.beginPath();ctx.arc(p.x,p.y,6,0,Math.PI*2);ctx.stroke();}
    if(drag){const from=Math.min(drag.x,drag.last),span=Math.abs(drag.last-drag.x);ctx.fillStyle='#89b5ed33';ctx.fillRect(from,top,span,height-top-bottom);}
  }
  function show(hit,px,py){
    if(!hit){tip.hidden=true;active=null;paint();return;}
    active=hit.index;paint();tip.innerHTML=chartPointText(hit.point);tip.hidden=false;
    tip.style.left=Math.max(0,Math.min(width-(tip.offsetWidth||290),px+16))+'px';
    tip.style.top=Math.max(0,Math.min(height-(tip.offsetHeight||130),py-(tip.offsetHeight||130)-12))+'px';
  }
  const position=event=>{const rect=canvas.getBoundingClientRect();return {px:Math.max(left,Math.min(width-right,(event.clientX-rect.left)*width/rect.width)),py:(event.clientY-rect.top)*height/rect.height};};
  const apply=(start,end)=>{view.range=clampRange(start,end);view.period='window';drawChart(report);};
  canvas.onpointerdown=event=>{if(event.button!==0)return;const p=position(event);drag={x:p.px,last:p.px,original:{...range}};tip.hidden=true;canvas.setPointerCapture?.(event.pointerId);};
  canvas.onpointermove=event=>{const p=position(event);if(drag){drag.last=p.px;paint();}else show(nearestChartPoint(points,p.px,p.py),p.px,p.py);};
  canvas.onpointerup=event=>{
    if(!drag)return;const p=position(event),d=drag;drag=null;canvas.releasePointerCapture?.(event.pointerId);
    if(Math.abs(p.px-d.x)<5){paint();show(nearestChartPoint(points,p.px,p.py),p.px,p.py);return;}
    if(view.mode==='pan'){const offset=(d.x-p.px)/(width-left-right)*(d.original.end-d.original.start);apply(d.original.start+offset,d.original.end+offset);}
    else apply(timeAt(Math.min(d.x,p.px)),timeAt(Math.max(d.x,p.px)));
  };
  canvas.onpointercancel=()=>{drag=null;paint();};
  canvas.onpointerleave=()=>{if(!drag){tip.hidden=true;active=null;paint();}};
  canvas.onblur=()=>{tip.hidden=true;};
  function zoom(factor,anchor=(range.start+range.end)/2){const fraction=(anchor-range.start)/(range.end-range.start),span=(range.end-range.start)*factor;apply(anchor-span*fraction,anchor+span*(1-fraction));}
  canvas.onwheel=event=>{event.preventDefault();zoom(event.deltaY<0?.75:1.35,timeAt(position(event).px));};
  let selectedIndex=0;
  const keyboard=points.map((point,index)=>({point,index})).filter(x=>sales.length?x.point.kind==='sale':true).sort((a,b)=>a.point.t-b.point.t);
  canvas.onfocus=()=>{const hit=keyboard[selectedIndex];if(hit)show(hit,hit.point.x,hit.point.y);};
  canvas.onkeydown=event=>{
    if(event.key==='Escape'){view.range=null;view.period='all';drawChart(report);return;}
    if(event.key==='+'||event.key==='='){event.preventDefault();zoom(.7);return;}
    if(event.key==='-'){event.preventDefault();zoom(1.4);return;}
    if(!['ArrowLeft','ArrowRight','Home','End'].includes(event.key)||!keyboard.length)return;
    event.preventDefault();selectedIndex=event.key==='Home'?0:event.key==='End'?keyboard.length-1:Math.max(0,Math.min(keyboard.length-1,selectedIndex+(event.key==='ArrowRight'?1:-1)));
    const hit=keyboard[selectedIndex];show(hit,hit.point.x,hit.point.y);
  };
  const period=$('market-chart-period');
  if(period){
    period.value=view.period;$('market-chart-dates').hidden=view.period!=='custom';
    $('chart-forecasts').checked=view.forecasts;
    $('chart-zoom-in').onclick=()=>zoom(.7);$('chart-zoom-out').onclick=()=>zoom(1.4);
    $('chart-reset').onclick=()=>{view.range=null;view.period='all';drawChart(report);};
    $('chart-drag-mode').textContent=view.mode==='select'?'Мышь: выделение':'Мышь: перемещение';
    canvas.style.cursor=view.mode==='pan'?'grab':'crosshair';
    $('chart-drag-mode').onclick=()=>{view.mode=view.mode==='select'?'pan':'select';drawChart(report);};
    $('chart-forecasts').onchange=event=>{view.forecasts=event.target.checked;drawChart(report);};
    period.onchange=()=>{
      view.period=period.value;
      if(view.period==='custom'){$('market-chart-dates').hidden=false;return;}
      if(view.period==='window')return;
      view.range=view.period==='all'?null:{start:Date.parse(report.downloaded)-Number(view.period)*day,end:Date.parse(report.downloaded)};
      drawChart(report);
    };
    $('market-chart-apply').onclick=()=>{
      const start=Date.parse($('market-chart-from').value+'T00:00:00'),endDate=new Date($('market-chart-to').value+'T00:00:00');endDate.setDate(endDate.getDate()+1);
      const end=endDate.getTime()-1;
      if(!Number.isFinite(start)||!Number.isFinite(end)||start>end){toast('Укажите корректные даты периода.');return;}
      view.from=$('market-chart-from').value;view.to=$('market-chart-to').value;view.range={start,end};view.period='custom';drawChart(report);
    };
  }
  paint();renderMarketHistory(report,view.range);loadMarketHistory(report);
}
