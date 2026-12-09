'use strict';
const $ = id => document.getElementById(id);
const session = document.querySelector('meta[name="lab-session"]').content;
const esc = value => String(value ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const wholeNumber = value => Math.sign(Number(value))*Math.round(Math.abs(Number(value)))||0;
const wholeText = value => String(value??'').replace(/(?<![\d.,])([+-]?\d+[.,]\d{1,2})(?=\s*%)/g,value=>String(wholeNumber(Number(value.replace(',','.')))));
const money = value => value == null || !Number.isFinite(Number(value)) ? '—' : wholeNumber(value).toLocaleString('ru-RU', {maximumFractionDigits: 0}) + ' ₽';
const dec = (value, suffix = '') => value == null || !Number.isFinite(Number(value)) ? '—' : wholeNumber(value).toLocaleString('ru-RU', {maximumFractionDigits: 0}) + suffix;
const when = value => value ? new Date(value).toLocaleString('ru-RU') : '—';
let state = null, group = '', selected = new Set(), cardsKey = '', groupsKey = '', reportKey = '', reportListKey='', reportIdentity='', pollPending = false, initialView = true;
let toastTimer, pendingAnalysis=null;
function toast(message) { $('toast').textContent = message; $('toast').hidden = false; clearTimeout(toastTimer); toastTimer = setTimeout(() => $('toast').hidden = true, 9000); }
async function api(path, data = undefined) {
  const response = await fetch(path, {method: data === undefined ? 'GET' : 'POST', headers: {'X-Lab-Session': session, 'Content-Type':'application/json'}, ...(data === undefined ? {} : {body: JSON.stringify(data)})});
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || 'Ошибка локальной программы');
  return result;
}
const panelNames=['catalog','opportunities','boost','report','watch','trades','trade-history'];
function tab(name) {
  for (const button of document.querySelectorAll('.tab')) button.classList.toggle('active', button.dataset.tab === name);
  for (const id of panelNames) $(id + '-panel').hidden = id !== name;
  if(name==='boost')renderBoost();
  if (name === 'opportunities') refreshMarketAssistant(true);
  if (name === 'trade-history') renderTradeProfit(state?.trades);
  if (name === 'report' && state?.report) requestAnimationFrame(() => drawChart(state.report));
}
function clockSettings() { return {timezone:Intl.DateTimeFormat().resolvedOptions().timeZone||'',utc_offset_minutes:-new Date().getTimezoneOffset()}; }
function settings() {
  return {region: $('region').value, days: +$('days').value, max_price: +$('max-price').value,
    fee: +$('fee').value, min_return: +$('min-return').value, item_limit: +$('item-limit').value,
    pages: +$('pages').value, request_budget: +$('request-budget').value,
    min_amount: +$('min-amount').value, max_amount: +$('max-amount').value,
    ...clockSettings(), outliers: $('outliers').checked, price_per_unit: $('price-mode').value === 'unit'};
}
function catalogPurchaseStock(){
  if(state?.trades?.error)return null;
  const stock=Object.create(null);
  for(const row of state?.trades?.open||[]){
    const quantity=Number(row.quantity);
    if(row.region===state.region&&(row.status??'open')==='open'&&Number.isFinite(quantity)&&quantity>0){
      stock[row.item.id]=(stock[row.item.id]||0)+quantity;
    }
  }
  return stock;
}
function sortedItems(source) {
  const items=[...source],sort=$('sort').value,direction=$('sort-dir').value==='asc'?1:-1;
  const purchases=sort==='ownership'?catalogPurchaseStock():null;
  const tiers={DEFAULT:0,RANK_PICKLOCK:0,RANK_NEWBIE:1,RANK_STALKER:2,RANK_VETERAN:3,RANK_MASTER:4,RANK_LEGEND:5,RANK_LEGENDARY:5};
  const byName=(a,b)=>a.name.localeCompare(b.name,'ru',{numeric:true,sensitivity:'base'});
  items.sort((a,b)=>{
    if(sort==='ownership')return (purchases?direction*(Number(Boolean(purchases[a.id]))-Number(Boolean(purchases[b.id]))):0)||byName(a,b);
    if(sort==='liquidity'){
      const la=a.liquidity,lb=b.liquidity,va=Boolean(la?.sortable),vb=Boolean(lb?.sortable);
      if(va!==vb)return va?-1:1;
      if(!va)return byName(a,b);
      const rate=direction*(la.sales_per_day-lb.sales_per_day);
      if(rate)return rate;
      const ca=la.buyouts,cb=lb.buyouts;
      if((ca!=null)!==(cb!=null))return ca!=null?-1:1;
      return (ca!=null?-direction*(ca-cb):0)||byName(a,b);
    }
    const scanned=Number(Boolean(b.scanned))-Number(Boolean(a.scanned));
    if(scanned)return scanned;
    if(sort==='name')return direction*byName(a,b);
    if(sort==='tier')return direction*((tiers[a.color]??0)-(tiers[b.color]??0))||byName(a,b);
    const ra=a.rank?.net_edge_pct,rb=b.rank?.net_edge_pct;
    const va=typeof ra==='number'&&Number.isFinite(ra),vb=typeof rb==='number'&&Number.isFinite(rb);
    if(va!==vb)return va?-1:1;
    return (va?direction*(ra-rb):0)||byName(a,b);
  });return items;
}
function visibleItems() {
  let items=[...(state?.items||[])];
  const query=$('search').value.trim().toLocaleLowerCase('ru');
  if(query)items=items.filter(x=>(x.name+' '+x.id).toLocaleLowerCase('ru').includes(query));
  if($('active-only').checked)items=items.filter(x=>x.has_lots);
  return sortedItems(items);
}
function renderLiquidity(item){
  const value=item.liquidity;
  if(!value?.sortable)return `<div class="card-liquidity muted">Ликвидность: ${value?.status==='stale'?'обновите историю':'недостаточно данных'}</div>`;
  const labels={high:'Высокая',medium:'Средняя',low:'Низкая',sample:'По выборке'};
  const competition=value.buyouts==null?'Конкуренция: обновите лоты':`${value.competition_complete?'':'От '}${dec(value.buyouts)} лотов с выкупом`;
  return `<div class="card-liquidity ${esc(value.level)}"><strong>Ликвидность: ${labels[value.level]||'По выборке'}</strong><span>${value.complete?'≈':'≥'} ${dec(value.sales_per_day)} сделок/сутки · 48 ч</span><small>${value.complete?'':'Частичная история · '}${esc(competition)}<br>Все варианты · история: ${esc(when(value.as_of))}</small></div>`;
}
function renderAuto(auto){
  if(!auto)return;
  $('auto-start').disabled=state.job.busy||auto.enabled||auto.active||!state.catalog_ready;
  $('auto-stop').disabled=!auto.enabled&&!auto.active;
  $('auto-pause').disabled=auto.enabled||auto.active;
  $('auto-status').textContent=auto.enabled||auto.active?
    `${auto.scope?.name||''}${auto.current?' · '+auto.current.name:''} · круг ${auto.cycle} · ${auto.done}/${auto.total} · в приоритете ${auto.queued} · запросов ${auto.calls}. ${auto.message}`:auto.message;
}
async function scanCard(id){
  if(!state?.connected){$('credentials').showModal();return;}
  try{await api('/api/scan',{...settings(),ids:[id],item_limit:1});await poll();if(state.auto?.enabled)toast('Предмет поставлен в приоритет автоскана.');}
  catch(error){toast(error.message);}
}
function renderGroups() {
  const groups = state.groups;
  if (!groups.length) return;
  const key = JSON.stringify(groups) + group;
  if (key === groupsKey) return;
  groupsKey = key;
  $('groups').innerHTML = groups.map(x => `<button data-group="${esc(x.id)}" class="${x.id === group ? 'active' : ''}">${esc(x.name)}<span>${x.count}</span></button>`).join('');
  $('category-title').textContent = groups.find(x => x.id === group)?.name || 'Каталог предметов';
}
function renderCards(force = false) {
  const items = visibleItems(), ownership=$('sort').value==='ownership', purchases=ownership?catalogPurchaseStock():null;
  $('sort-dir').querySelector('[value="desc"]').textContent=ownership?'Сначала есть в покупках':'По убыванию ↓';
  $('sort-dir').querySelector('[value="asc"]').textContent=ownership?'Сначала нет в покупках':'По возрастанию ↑';
  $('catalog-purchases-note').hidden=!ownership;
  $('catalog-purchases-note').textContent=purchases===null?'Не удалось прочитать журнал. Наличие в покупках не определено; карточки расположены по названию.':
    'Наличие — непроданные позиции в «Покупки-Продажи» выбранного региона, независимо от заточки и характеристик. Внутри групп — по названию. Порядок обхода уже запущенного автоскана сохраняется.';
  const key = JSON.stringify({items:state.items, purchases, visible:items.map(x=>x.id), selected:[...selected], group, active:$('active-only').checked, query:$('search').value, sort:$('sort').value,direction:$('sort-dir').value, ready:state.catalog_ready, candidates:state.group_candidates, confirmed:state.group_confirmed, unchecked:state.group_unchecked});
  if (!force && key === cardsKey) return;
  cardsKey = key;
  $('selected-count').textContent = selected.size + ' выбрано';
  $('watch-selected').disabled = !selected.size;
  $('card-count').textContent = `${items.length} показано / ${state.items.length} в разделе · наличие или продажи подтверждены для ${state.group_confirmed ?? 0}`;
  if (!items.length && state.catalog_ready) {
    const loaded = state.items.length;
    let title, message, action;
    if (loaded && $('active-only').checked) {
      const scanned = state.items.filter(x=>x.scanned).length;
      title = scanned ? 'В последнем скане нет лотов по этим условиям' : 'Карточки скрыты фильтром наличия';
      message = scanned ? 'Наличие проверяется сканированием. Можно показать карточки и обновить скан.' : 'Каталог загружен, но наличие этих предметов ещё не сканировалось. Фильтр наличия пока скрывает их.';
      action = '<button class="primary" data-show-catalog="true">Показать карточки каталога</button>';
    } else if (loaded) {
      title = 'По этому поиску карточек нет';
      message = 'Карточки загружены. Сбросьте поиск, чтобы увидеть весь текущий раздел.';
      action = '<button class="primary" data-show-catalog="true">Сбросить фильтры</button>';
    } else {
      title = 'В разделе пока нет доступных Item ID';
      message = group==='battlepass' ? 'В Excel у пропусков не указаны подтверждённые Item ID. После уточнения здесь появятся карточки.' : 'В приложенном списке нет доступных для этого региона предметов.';
      action = '';
    }
    $('cards').innerHTML = `<div class="empty wide-empty"><div class="empty-icon">⌕</div><h3>${title}</h3><p>${message}</p>${action}</div>`;
    return;
  }
  if (!state.catalog_ready) return;
  $('cards').innerHTML = items.map(item => {
    const rank = item.rank;
    const age=Date.now()-Date.parse(item.scanned), expired=item.best?.end&&Date.parse(item.best.end)<=Date.now();
    const stale=Boolean(item.scanned)&&(age>1800000||age< -60000||expired);
    const price = item.best ? money(item.best.unit_price) + '<small> / шт.</small>'+ (stale?'<small class="last-scan">Последняя известная цена</small>':'') : item.scanned ? ({absent:'Предмета нет на аукционе',filtered:'Нет лотов по фильтрам',no_buyout:'Нет лотов с выкупом',unconfirmed:'Нет актуальных лотов в ответе API'}[item.market_status]||'Нет подходящих лотов') : 'Ещё не сканировался';
    const tag = rank?.net_edge_pct != null ? `<span class="tag ${rank.net_edge_pct > 0 ? '' : 'warn'}">${dec(rank.net_edge_pct, '%')} при медиане</span>` : `<span>${esc(item.id)}</span>`;
    return `<article class="card ${selected.has(item.id) ? 'selected' : ''}" data-item="${esc(item.id)}"><input class="pick" type="checkbox" aria-label="Выбрать ${esc(item.name)}" data-pick="${esc(item.id)}" ${selected.has(item.id) ? 'checked' : ''}><div class="card-image"><img loading="lazy" src="/image/${encodeURIComponent(item.id)}" alt=""></div>${itemName(item,'h3')}<div class="card-sub">${item.scanned ? `${item.lots_count || 0} лотов · ${item.model_days ?? 0} дней истории<br><small>Скан: ${esc(when(item.scanned))}</small>` : esc(item.category_label || item.category)}</div>${ownership?`<div class="card-purchases ${purchases?.[item.id]?'positive':'muted'}">${purchases===null?'Наличие в покупках неизвестно':purchases[item.id]?'В покупках: '+dec(purchases[item.id])+' шт.':'Нет в покупках'}</div>`:''}${renderLiquidity(item)}<div class="price ${item.best ? '' : 'unscanned'}">${price}</div>${renderStackPrices(item,item.best)}<div class="card-bottom">${tag}<button data-scan-one="${esc(item.id)}">Сканировать</button><button data-watch="${esc(item.id)}">В отслеживание</button><button data-analyze="${esc(item.id)}" ${rank ? '' : 'disabled'}>Анализ ↗</button></div></article>`;
  }).join('');
  for (const image of $('cards').querySelectorAll('img')) image.addEventListener('error', () => { image.parentElement.innerHTML = '<span class="no-image">◈</span>'; }, {once:true});
}
function supportsStackPrices(item,lot){
  const singles=new Set(['weapon','armor','attachment','weapon_modules','melee','container','containers','backpack','backpacks','device','cosmetics','premium','battlepass']);
  return !singles.has(item?.group)&&Boolean(item?.stack_prices||lot?.amount>1);
}
function renderStackPrices(item,lot){
  if(!lot||!supportsStackPrices(item,lot))return '';
  return `<div class="stack-quote"><b>Лот: ${dec(lot.amount)} шт. · ${money(lot.total_price)}</b><div>10 шт. ≈ ${money(lot.unit_price*10)}<br>100 шт. ≈ ${money(lot.unit_price*100)}</div><small>Пересчёт по цене за штуку. Наличие такого объёма не проверено; найденный лот продаётся целиком.</small></div>`;
}
function rankClass(item) {
  const key=String(item?.color||'').toUpperCase();
  return {DEFAULT:'rank-default',RANK_PICKLOCK:'rank-default',RANK_NEWBIE:'rank-newbie',RANK_STALKER:'rank-stalker',RANK_VETERAN:'rank-veteran',RANK_MASTER:'rank-master',RANK_LEGEND:'rank-legend',RANK_LEGENDARY:'rank-legend'}[key]||'rank-default';
}
function itemName(item, tag='span') {
  if(!['span','h2','h3'].includes(tag))tag='span';
  const labels={'rank-newbie':'Новичок','rank-stalker':'Сталкер','rank-veteran':'Ветеран','rank-master':'Мастер','rank-legend':'Легенда'};
  const cls=rankClass(item),label=labels[cls];
  return `<${tag} class="item-name ${cls}"${label?' title="Ранг: '+label+'"':''}>${esc(item?.name)}</${tag}>`;
}
function table(headers, rows) { return `<div class="table-wrap"><table><thead><tr>${headers.map(x => `<th>${esc(x)}</th>`).join('')}</tr></thead><tbody>${rows.map(row => `<tr>${row.map(x => `<td>${x}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`; }
function resourcesTable(methods) {
  return table(['Метод','Время, с','Пик ОЗУ, МБ','CPU, с (набл.)','Средняя доля CPU ПК','Состояние'], methods.map(x => [esc(x.name), dec(x.resources.wall_seconds), dec(x.resources.peak_ram_mb), dec(x.resources.cpu_seconds_observed), dec(x.resources.mean_pc_cpu_pct_observed, '%'), x.error ? esc(x.error) : x.cache_hit ? 'Сохранённый расчёт' : 'Рассчитан']));
}
function renderReport(report) {
  if (!report) return;
  if(pendingAnalysis&&state?.job.busy&&(report.item.id!==pendingAnalysis.id||report.region!==pendingAnalysis.region))return;
  const identity = JSON.stringify([report.item.id, report.region, report.analyzed]);
  const key = identity + '|' + JSON.stringify([report.revision,report.processing,report.ai,tradePlan(report).status,state?.job.busy]);
  if (key === reportKey) return;
  const newReport = identity !== reportIdentity;
  reportKey = key; reportIdentity = identity;
  const s = report.summary;
  const methods = report.methods || [];
  const valid = methods.filter(x => !x.error);
  const decisionRows = report.decisions.map(x => [`${x.days === 1 ? 'От суток' : x.days+' дней'}<br><small>${esc(x.date)} UTC</small>`, money(x.target), `${money(x.model_min)} — ${money(x.model_max)}`, `<span class="${x.net_roi_pct > 0 ? 'positive' : 'negative'}">${dec(x.net_roi_pct, '%')}</span>`, money(x.max_entry_heuristic), x.candidate ? '<span class="positive">Кандидат*</span>' : x.validated ? 'Условия не пройдены' : 'Мало проверок']);
  let html = `<div class="report-head"><img src="/image/${encodeURIComponent(report.item.id)}" alt=""><div><div class="eyebrow">${esc(report.region)} · АНАЛИЗ НА ОСНОВЕ ДАННЫХ</div>${itemName(report.item,'h2')}<p>Лоты: ${esc(when(report.lots_downloaded||report.downloaded))} · История: ${esc(when(report.downloaded))}</p></div><span class="spacer"></span><button class="primary" data-refresh-analysis="${esc(report.item.id)}" ${state?.job.busy?'disabled':''} title="Заново загрузить лоты и историю, пересчитать анализ">Обновить ↻</button><button class="secondary" data-watch="${esc(report.item.id)}">В отслеживание</button><button class="primary" data-report-purchase="${esc(report.item.id)}">Куплено</button></div>`;
  html += renderHistoryOverview(report);
  html += renderBriefing(report);
  html += renderTradePlan(report);
  html += personalTradesShell(report);
  html += renderSaleScenarios(report);
  html += renderCurrentAssessment(report);
  html += renderFuturePrices(report);
  html += renderPurchaseTiming(report);
  const hm=report.history_meta||{};
  let details = '<details class="report-details"><summary>Подробности данных и расчёта</summary>';
  details += `<div class="metric-grid"><div class="metric"><span>Дешёвый полученный лот / шт.</span><strong>${money(s.cheapest?.unit_price)}</strong><small>Среди сопоставимых предложений API</small></div><div class="metric"><span>Медиана продаж за 7 дней</span><strong>${money(s.recent_median)}</strong><small>${s.recent_sales} наблюдаемых сделок</small></div><div class="metric"><span>История для моделей</span><strong>${report.series_days} дн.</strong><small>Полные дни до вчера, без заполнения дыр</small></div><div class="metric"><span>Фильтр выбросов</span><strong>${report.removed}</strong><small>Исключено кандидатов; некорректных строк: ${report.invalid}</small></div></div>`;
  details += `<section class="report-block"><div class="section-line"><div><h3>ГЛУБИНА ПОЛУЧЕННОЙ ИСТОРИИ</h3><p class="muted">Загруженная выборка и полнота рынка — разные вещи</p></div><button class="primary" data-deepen="${esc(report.item.id)}">Углубить до ${esc(report.settings.days)} дней</button></div><p>Последний запрос: <strong>${hm.received_count ?? '—'}</strong> записей; API сообщает всего <strong>${hm.total_api ?? '—'}</strong> для предмета (все варианты). В локальном архиве: <strong>${hm.archive_records ?? '—'}</strong>.</p><p>Получено с API: <strong>${esc(when(hm.oldest_sale))}</strong> — <strong>${esc(when(hm.newest_sale))}</strong>. В отобранных наблюдениях: ${hm.observed_days ?? '—'} дней; полных дней: ${hm.complete_days ?? '—'}; подряд до вчера: ${report.series_days}.</p><p class="fine">Состояние загрузки: ${esc(hm.stop_reason || 'старый формат отчёта')}. «Обновить»: до 5 страниц истории, общий бюджет 24 запроса. «Углубить»: до 100 страниц за проход, бюджет 240 запросов. При повторе страниц проверяются два официальных адреса и дополнительный OAuth-доступ. Повторяющиеся страницы не добавляются второй раз. Пропущенные цены не создаются.</p></section>`;
  const audit=hm.variant_audit||{};
  if(audit.options?.length){
    details += `<section class="report-block"><h3>КАКАЯ ЧАСТЬ ИСТОРИИ ИСПОЛЬЗУЕТСЯ</h3><p>В архиве: <b>${audit.raw_records}</b> записей. С корректными ценой и датой: <b>${audit.valid_records}</b>. В периоде и по количеству: <b>${audit.period_and_amount_records}</b>. Совпали с выбранными характеристиками: <b>${audit.matching_variant_records}</b>; другие варианты: <b>${audit.other_variant_records}</b>.</p><p class="fine">Автовыбор ищет самый представленный в истории вариант среди полученных лотов, а не редкую комплектацию самого дешёвого предложения. Разные варианты не объединяются. Это отдельный вопрос от глубины загрузки API.</p><div class="variant-controls"><label class="wide">Вариант для разбора<select id="variant-choice"><option value="__auto__">Автоматически: наиболее представленный среди полученных лотов</option>${audit.options.map(v=>`<option value="${esc(v.signature)}" ${v.signature===report.variant&&report.settings.variant?'selected':''}>${v.sales} сделок · ${v.days} дней · ${esc(v.signature.slice(0,140))}</option>`).join('')}</select></label><button class="secondary" data-variant="${esc(report.item.id)}">Пересчитать этот вариант</button></div></section>`;
  }
  if(hm.oauth_probe) details += `<div class="notice">Дополнительная проверка OAuth: ${hm.oauth_probe.status==='checked'?'получено '+hm.oauth_probe.rows+' записей; результат '+esc(hm.oauth_probe.stop_reason):esc(hm.oauth_probe.message)}. Выбранный доступ: ${hm.auth==='oauth'?'OAuth':'Client ID / Secret'}. Этот способ не гарантирует обход повторяющихся страниц.</div>`;
  details += `<div class="conclusion">${esc(report.conclusion)}</div>`;
  const ai = report.ai || {};
  const aiUsed = ai.status==='ok' && ai.format_version===2 && ai.sections;
  const sections = aiUsed ? ai.sections : report.local_explanation;
  const aiLabels = {observations:'Основание', buy:'Покупка', sell:'Продажа', risks:'Главный риск'};
  html += `<section class="report-block"><div class="section-line"><div><h3>${aiUsed?'ОБЪЯСНЕНИЕ ИИ · POLLINATIONS':'КОРОТКОЕ ОБЪЯСНЕНИЕ'}</h3></div><button class="secondary" data-explain="${esc(report.item.id)}">Получить объяснение</button></div>`;
  if (sections) {
    const stale=tradePlan(report).stale;
    html += Object.entries(aiLabels).map(([key,label])=>{
      const sentence=key==='buy'&&stale?'Снимок лотов устарел. Обновите его перед покупкой.':sections[key];
      return sentence?`<p class="ai-paragraph"><b>${label}.</b> ${esc(wholeText(sentence))}</p>`:'';
    }).join('');
  }
  if (aiUsed) html += `<details><summary>Об объяснении ИИ</summary><p class="fine">${esc(ai.model)} · ${dec(ai.wall_seconds)} с · токенов ${dec(ai.usage?.total_tokens)}. ИИ выбрал главные основания. Программа рассчитала цены и составила фразы.</p></details>`;
  else if(ai.message) html += `<p class="fine">${esc(ai.message)}</p>`;
  html += '</section>';
  const reasons = [...s.reasons, ...report.history_notes];
  details += `<section class="report-block"><h3>ЧТО ВИДНО В ДАННЫХ</h3><ul>${reasons.map(x=>`<li>${esc(wholeText(x))}</li>`).join('')}</ul></section>`;
  const historyMedian=chartHistoryMedian(report);
  const medianLabel=historyMedian?`<span class="legend-median">● ${historyMedian.sampleOnly?'Медиана показанных продаж':'Общая медиана продаж'} · ${money(historyMedian.price)} / шт. · ${dec(historyMedian.records)} сделок</span>`:'';
  html += `<section class="report-block"><h3>ИСТОРИЯ И ПРОГНОЗЫ</h3><div class="chart-legend"><span class="legend-green">● Реальные продажи · ${report.series_days<2?'часовая медиана по выборке':'дневная медиана'}</span><span class="legend-blue">● StatsForecast</span><span>● Прогноз по недавней медиане</span>${medianLabel}</div>${chartControls(report)}<div class="chart-wrap"><canvas id="price-chart" tabindex="0" aria-label="График продаж: наведите на точку или используйте стрелки для просмотра цен"></canvas><div id="chart-tooltip" class="chart-tooltip" role="status" hidden></div></div><p class="fine">Наведите на точку: дата, время записи API и цена продажи за единицу. ${report.chart_meta?.sampled?'Показана выборка '+report.chart_meta.shown+' из '+report.chart_meta.total+' сделок. ':''}Линия — ${report.series_days<2?'часовая медиана полученных сделок':'дневная медиана'}. Янтарный пунктир — общая медиана продаж на графике. Модельные прогнозы показаны отдельно. Колёсико — масштаб, выделение мышью — участок; переключите режим для перемещения.</p><p id="market-range-stats" class="fine" role="status"></p><h3>ПОЛУЧЕННЫЕ ПРОДАЖИ ПО ДНЯМ</h3><div id="market-sales-days"></div></section>`;
  if (decisionRows.length) details += `<section class="report-block"><h3>СРОКИ И УСЛОВНЫЕ ЦЕЛИ</h3>${table(['Срок / дата','Цель, ₽/шт.','Разброс методов','Доход после комиссии','Порог входа*','Оценка'],decisionRows)}<p class="fine">*Порог входа — эвристика с поправкой на наблюдаемую ошибку, комиссию ${report.settings.fee}% и желаемый доход ${report.settings.min_return}%. Это не гарантия. При недостатке проверок порог не показывается. Прибыль рассчитана от полученного дешёвого лота; расходы сверх комиссии не учтены.</p></section>`;
  const validationRows = [];
  for (const method of methods) {
    if (method.error) { validationRows.push([esc(method.name), '—','—','—',esc(method.error)]); continue; }
    for (const h of [1,7,14,30,60,90]) {
      const v = method.validation?.[String(h)] || {windows:0};
      validationRows.push([esc(method.name), `${h} дн.`, v.windows, money(v.mae), v.windows ? dec(v.wape,'% WAPE') : 'Недостаточно истории']);
    }
  }
  if (validationRows.length) details += `<section class="report-block"><h3>ПРОВЕРКА НА ПРОШЛОМ · ОДИНАКОВЫЕ ДАТЫ И ДАННЫЕ</h3>${table(['Метод','Срок','Проверок','Средняя ошибка, ₽','Относительная ошибка'], validationRows)}<p class="fine">Сравнивается цена в конечную дату каждого срока. Чем меньше ошибка, тем лучше. До 3 проверочных дат — предварительный тест, не надёжная оценка будущей точности.</p></section>`;
  if((hm.diagnostics||[]).length) details += `<section class="report-block"><h3>ДИАГНОСТИКА ПОСТРАНИЧНОЙ ЗАГРУЗКИ</h3>${table(['Адрес / способ','offset','Просили / получили','CF-кэш','Возраст кэша, с','Свежий ответ запрошен','Самая ранняя запись','Хэш ответа'],hm.diagnostics.map(d=>[esc(d.base)+'<br><small>'+esc(d.kind==='oauth_token'?'Получение OAuth-токена':d.auth==='oauth'?'OAuth':'Client ID / Secret')+'</small>',d.offset??'—',`${d.limit??'—'} / ${d.received??'—'}`,esc(d.headers?.['CF-Cache-Status']||'—'),esc(d.headers?.Age||'—'),d.fresh_requested?'Да':'Нет',esc(when(d.oldest)),esc((d.payload_sha256||'').slice(0,12)||'—')]))}<p class="fine">Отсутствие заголовка кэша не доказывает отсутствие кэширования. Cache-Control: no-cache — запрос свежести, сервер может его не выполнить.</p></section>`;
  const lots = report.lots.filter(x => new Date(x.end).getTime() > Date.now());
  html += `<section class="report-block"><details><summary>Показать текущие сопоставимые лоты</summary><p class="fine">${esc(report.lot_scope)} Доступность в игре могла измениться. Исчезновение лота не считается подтверждённой продажей.</p>${lots.length ? table(['Количество','Выкуп всего лота','За единицу','Окончание'], lots.slice(0,50).map(x=>[dec(x.amount),money(x.total_price),money(x.unit_price),esc(when(x.end))])) : '<p>Не осталось подходящих неистёкших лотов.</p>'}<details><summary>Сопоставляемые характеристики варианта</summary><pre class="variant">${esc(report.variant)}</pre></details></details></section>`;
  details += `<section class="report-block"><h3>ПОДРОБНОСТИ РАСЧЁТА</h3><ul>${(report.explanations || ['Истории недостаточно: вывод о будущем росте не сформирован.']).map(x=>`<li>${esc(wholeText(x))}</li>`).join('')}</ul><p class="fine">В истории price трактуется как ${report.settings.price_per_unit ? 'цена одной единицы' : 'цена всего лота (делится на amount)'}. Настройка влияет на все расчёты.</p></section>`;
  html += details + '</details>';
  $('report').innerHTML = html;
  renderPersonalTrades(report,state.trades);
  if(newReport) tab('report');
  else if(!$('report-panel').hidden) requestAnimationFrame(()=>drawChart(report));
}
async function poll() {
  if(pollPending)return;pollPending=true;
  try {
    state=await api('/api/state');
    if(initialView){$('region').value=state.region;initialView=false;}
    if(state.catalog_ready){group=state.active_group||group;}
    $('ai-settings').textContent=state.ai?.enabled&&state.ai?.configured?'ИИ настроен':'Настройки ИИ';
    $('connect').textContent=`API 1 ${state.connected?'✓':'—'} · API 2 ${state.secondary_connected?'✓':'—'}`;
    $('job-message').textContent=state.job.busy?state.job.message:state.auto?.enabled?state.auto.message:state.job.message;
    $('catalog-status').textContent=state.job.busy?state.job.message:state.catalog_ready?'Каталог загружен. В разделе подтверждено: '+state.group_confirmed+'. Наличие и цены проверяются кнопкой «Сканировать выбранные».':state.job.message;
    $('job-count').textContent=state.job.total?`${state.job.done}/${state.job.total} · API: ${state.job.calls}`:'';
    $('job-dot').classList.toggle('busy',state.job.busy);
    $('progress').max=state.job.total||1;$('progress').value=state.job.done||0;
    for(const id of ['verify','scan']) $(id).disabled=state.job.busy;
    $('batch').disabled=state.job.busy;
    $('region').disabled=state.job.busy;
    $('stop').disabled=!state.job.busy&&!state.auto?.enabled&&!state.auto?.active;
    $('events').innerHTML=state.events.map(x=>`<div>${esc(x.time)} · ${esc(x.message)}</div>`).join('');
    const listKey=JSON.stringify(state.reports||[]);
    if(listKey!==reportListKey){reportListKey=listKey;$('report-choice').innerHTML='<option value="">Выберите предмет…</option>'+(state.reports||[]).map(x=>`<option value="${esc(x.region+':'+x.id)}">${esc(x.region+' · '+x.name)}</option>`).join('');}
    const phase=state.report?.processing;
    $('report-processing').hidden=!pendingAnalysis&&!phase;
    $('report-processing').textContent=pendingAnalysis&&state.job.busy?state.job.message:phase?.message||state.job.message;
    if(!state.job.busy)pendingAnalysis=null;
    if (state.sounds) {
      $('opportunities-sound').checked = state.sounds.enabled.opportunities;
      $('watch-sound').checked = state.sounds.enabled.watch;
      $('boost-sound').checked = state.sounds.enabled.opportunities;
      $('sound-status').textContent = state.sounds.error || '';
      $('sound-status').hidden = !state.sounds.error;
    }
    renderGroups();renderCards();renderReport(state.report);renderWatch(state.watch);renderTradeBook(state.trades);renderPersonalTrades(state.report,state.trades);renderAuto(state.auto);renderBoost();refreshMarketAssistant();
    if(!state.catalog_ready && !state.job.busy) $('cards').innerHTML='<div class="empty wide-empty"><h3>Не удалось открыть каталог</h3><p>'+esc(state.job.message)+'</p><button data-retry-catalog="true" class="secondary">Повторить подключение</button></div>';
    if(state.catalog_ready)$('catalog-note').textContent='Состав раздела загружен целиком. Наличие и цены проверяются сканированием; непроверенные карточки доступны для выбора и отслеживания.';
    if(state.report)$('report-choice').value=state.report.region+':'+state.report.item.id;
  } catch(error) { $('job-message').textContent='Программа недоступна. Проверьте окно запуска.'; }
  finally { pollPending=false; }
}
async function loadCatalog() {
  try { selected.clear(); $('active-only').checked=false; cardsKey=''; await api('/api/catalog',{region:$('region').value,group});tab('catalog');await poll(); } catch(error){toast(error.message);}
}
async function openAnalysis(id,extras={}){
  const region=extras.region||state.region;
  const watchItem=extras.from_watch?[...(state.watch?.rules||[]),...(state.watch?.alerts||[])]
    .find(row=>row.region===region&&row.item.id===id)?.item:null;
  const item=watchItem||state.items.find(x=>x.id===id)||(state.trades?.open||[]).find(x=>x.region===region&&x.item.id===id)?.item||state.report?.item;
  let saved=false;
  try{await api('/api/show-report',{id,region});await poll();saved=true;}catch{}
  if(state.job.busy){if(saved)tab('report');toast('Сейчас выполняется другая задача. Сохранённый разбор доступен без пересчёта.');return;}
  pendingAnalysis={id,region};
  if(!saved){reportKey='';$('report').innerHTML=`<div class="report-block"><h2>${esc(item?.name||id)}</h2><p>Открываем разбор по загруженной истории…</p><p class="fine">Модели и объяснение ИИ появятся по мере готовности.</p></div>`;}
  $('report-processing').hidden=false;$('report-processing').textContent='Подготовка разбора…';tab('report');
  try{await api('/api/analyze',{id,fetch_history:false,...clockSettings(),...extras});await poll();}
  catch(error){pendingAnalysis=null;$('report-processing').textContent=error.message;toast(error.message);}
}
async function scan() {
  if(!state?.connected){$('credentials').showModal();return;}
  const ids=selected.size?[...selected]:visibleItems().map(x=>x.id);
  if(!ids.length){toast('Дождитесь каталога или снимите фильтр наличия.');return;}
  try{await api('/api/scan',{...settings(),ids});await poll();}catch(error){toast(error.message);}
}
for(const button of document.querySelectorAll('.tab')) button.addEventListener('click',()=>tab(button.dataset.tab));
$('connect').addEventListener('click',()=>{$('credential-profile').value='main';$('client-id').value=state?.api_profiles?.main?.client_id||'';$('credentials').showModal();});
$('credential-profile').onchange=event=>{$('client-id').value=state?.api_profiles?.[event.target.value]?.client_id||'';$('client-secret').value='';};
$('ai-settings').addEventListener('click',()=>{const a=state?.ai||{};$('ai-enabled').checked=a.enabled!==false;$('ai-model').value=a.model||'openai/gpt-5.4-nano';$('ai-status').textContent=a.configured?'Ключ установлен. Доступ проверится при получении объяснения.':'Ключ ещё не установлен.';$('ai-key').value='';$('ai-dialog').showModal();});
$('ai-close').addEventListener('click',()=>{$('ai-key').value='';$('ai-dialog').close();});
$('ai-dialog').addEventListener('close',()=>$('ai-key').value='');
$('ai-form').addEventListener('submit',async event=>{event.preventDefault();try{await api('/api/ai-settings',{key:$('ai-key').value,model:$('ai-model').value,enabled:$('ai-enabled').checked});$('ai-key').value='';$('ai-dialog').close();await poll();toast('Настройки ИИ сохранены.');}catch(error){toast(error.message);}});
$('close-dialog').addEventListener('click',()=>$('credentials').close());
$('credentials-form').addEventListener('submit',async event=>{event.preventDefault();try{await api('/api/connect',{profile:$('credential-profile').value,client_id:$('client-id').value,secret:$('client-secret').value,base:$('api-base').value});$('client-secret').value='';$('credentials').close();await poll();}catch(error){toast(error.message);}});

async function verifyCatalog(){if(!state?.connected){$('credentials').showModal();return;}try{await api('/api/verify-catalog',{...settings(),recheck:$('recheck').checked});await poll();}catch(error){toast(error.message);}}
$('verify').addEventListener('click',verifyCatalog);
$('watch-selected').addEventListener('click',()=>bulkWatch([...selected],state.region));
$('scan').addEventListener('click',scan);
$('report').addEventListener('click',async event=>{const purchase=event.target.closest('[data-report-purchase]');if(purchase){const report=state.report;if(report&&report.item.id===purchase.dataset.reportPurchase)openTradeDialog(null,'create',report.item,{origin:'report',region:report.region});return;}const refresh=event.target.closest('[data-refresh-analysis]');if(refresh){
    if(!state?.connected){$('credentials').showModal();return;}
    pendingAnalysis={id:refresh.dataset.refreshAnalysis,region:state.report.region};refresh.disabled=true;
    try{await api('/api/refresh-analysis',{id:pendingAnalysis.id,region:pendingAnalysis.region,...clockSettings()});await poll();}
    catch(error){pendingAnalysis=null;refresh.disabled=false;toast(error.message);}return;}
    const variantButton=event.target.closest('[data-variant]');if(variantButton){await openAnalysis(variantButton.dataset.variant,{variant:$('variant-choice').value});return;}const watchButton=event.target.closest('[data-watch]');if(watchButton){await addWatch(watchButton.dataset.watch,state.report.region);return;}const aiButton=event.target.closest('[data-explain]');if(aiButton){try{await api('/api/explain',{id:aiButton.dataset.explain,region:state.report.region});await poll();}catch(error){toast(error.message);}return;}const button=event.target.closest('[data-deepen]');if(!button)return;try{await api('/api/deepen',{id:button.dataset.deepen,...clockSettings(),days:state.report.settings.days,pages:100,request_budget:240});await poll();}catch(error){toast(error.message);}});
$('batch').addEventListener('click',async()=>{const ids=visibleItems().filter(x=>x.rank&&(!selected.size||selected.has(x.id))).map(x=>x.id);try{await api('/api/analyze-batch',{ids,forecast_limit:+$('forecast-limit').value,...clockSettings()});await poll();}catch(error){toast(error.message);}});
$('report-choice').addEventListener('change',async()=>{const [region,id]=$('report-choice').value.split(':');if(!id)return;pendingAnalysis=null;try{await api('/api/show-report',{region,id});await poll();}catch(error){toast(error.message);}});
$('stop').addEventListener('click',()=>api('/api/stop',{}).catch(error=>toast(error.message)));
$('advanced-toggle').addEventListener('click',()=>$('advanced').hidden=!$('advanced').hidden);
$('groups').addEventListener('click',event=>{const button=event.target.closest('[data-group]');if(button&&!state.job.busy){group=button.dataset.group;loadCatalog();}});
$('region').addEventListener('change',()=>{group='';selected.clear();loadCatalog();});
for(const id of ['search','sort-dir','active-only']) $(id).addEventListener('input',()=>renderCards(true));
$('select-visible').addEventListener('click',()=>{const visible=visibleItems();const all=visible.length&&visible.every(x=>selected.has(x.id));for(const x of visible)all?selected.delete(x.id):selected.add(x.id);renderCards(true);});
$('cards').addEventListener('change',async event=>{if(event.target.dataset.pick){const id=event.target.dataset.pick;event.target.checked?selected.add(id):selected.delete(id);renderCards(true);if(event.target.checked&&state.auto?.enabled){try{await api('/api/auto-priority',{ids:[id],region:state.region});await poll();toast('Предмет поставлен в приоритет.');}catch(error){toast(error.message);}}}});
$('cards').addEventListener('click',async event=>{const scanButton=event.target.closest('[data-scan-one]');if(scanButton){await scanCard(scanButton.dataset.scanOne);return;}const watchButton=event.target.closest('[data-watch]');if(watchButton){await addWatch(watchButton.dataset.watch,state.region);return;}if(event.target.closest('[data-retry-catalog]')){loadCatalog();return;}if(event.target.closest('[data-show-catalog]')){$('active-only').checked=false;$('search').value='';renderCards(true);return;}if(event.target.closest('[data-verify]')){verifyCatalog();return;}const button=event.target.closest('[data-analyze]');if(!button)return;await openAnalysis(button.dataset.analyze);});
$('shutdown').addEventListener('click',async()=>{try{await api('/api/shutdown',{});$('job-message').textContent='Программа завершена. Эту вкладку можно закрыть.';}catch(error){toast(error.message);}});
window.addEventListener('resize',()=>{if(state?.report)drawChart(state.report);});
$('sort').addEventListener('change',()=>{$('sort-dir').value=$('sort').value==='name'?'asc':'desc';renderCards(true);});
$('auto-start').addEventListener('click',async()=>{
  if(!state?.connected){$('credentials').showModal();return;}
  try{await api('/api/auto-start',{...settings(),order:sortedItems(state.items).map(x=>x.id),cycle_pause:Number($('auto-pause').value)});await poll();toast('Автоскан всей категории запущен.');}catch(error){toast(error.message);}
});
$('auto-stop').addEventListener('click',()=>api('/api/auto-stop',{}).then(poll).catch(error=>toast(error.message)));
function wholeInput(value){return value==null||value===''?'':Number.isFinite(Number(value))?String(wholeNumber(value)):'';}
document.addEventListener('change',event=>{
  const input=event.target;
  if(input.matches('input[type="number"]')&&input.value!==''){
    const rounded=wholeInput(input.value);
    if(rounded!==input.value){input.value=rounded;input.dispatchEvent(new Event('input',{bubbles:true}));}
  }
},true);
setupWatch();setupTrades();
setupMarketAssistant();
poll().then(()=>{if(typeof location!=='undefined'){const target=new URLSearchParams(location.search).get('tab');if(panelNames.includes(target))tab(target);}});setInterval(poll,1200);
