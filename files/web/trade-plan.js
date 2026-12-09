'use strict';

// Display only a locally calculated signal. Remote AI prose cannot create a plan.
function tradePlan(report, now = Date.now()) {
  const stored = report.forecast_plan || report.trade_plan;
  if (stored?.status === 'estimate' && [stored.entry, stored.target].every(x => typeof x === 'number' && Number.isFinite(x) && x > 0)) {
    const downloaded = Date.parse(report.lots_downloaded || report.downloaded);
    const stale = !Number.isFinite(downloaded) || now - downloaded > 30*60*1000 || downloaded > now+60*1000;
    return {...stored, status: stale ? 'historical' : 'estimate', stale,
      days: stored.holding_days, date: stored.source === 'validated_forecast' ? stored.date : null};
  }
  if (stored?.status === 'unavailable') return stored;
  const decisions = report.decisions || [];
  const positive = value => typeof value === 'number' && Number.isFinite(value) && value > 0;
  const candidates = decisions.filter(d => d.candidate === true && d.validated === true &&
    [1, 7, 14, 30].includes(d.days) && positive(d.max_entry_heuristic) &&
    Math.floor(d.max_entry_heuristic) >= 1 && positive(d.target) &&
    typeof d.date === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(d.date) &&
    Number.isFinite(Date.parse(d.date + 'T00:00:00Z')));
  if (!candidates.length) {
    return {status: 'unavailable', reason: report.series_days < 14
      ? 'Истории пока недостаточно: цена покупки, цель продажи и срок не подтверждены. Сначала углубите историю.'
      : 'Подтверждённого сигнала покупки по выбранным условиям нет. Рекомендуемые цены и срок пока не определены.'};
  }
  const downloaded = Date.parse(report.downloaded);
  if (!Number.isFinite(downloaded) || now - downloaded > 30 * 60 * 1000 || downloaded > now + 60 * 1000) {
    return {status: 'stale', reason: 'Снимок цен устарел или его время не распознано. Обновите сканирование и анализ, чтобы получить актуальные ориентиры.'};
  }
  // Prefer the nearest horizon which passed every local candidate condition.
  const selected = [...candidates].sort((a, b) => a.days - b.days)[0];
  return {status: 'ready', entry: Math.floor(selected.max_entry_heuristic), target: selected.target,
    days: selected.days, date: selected.date,
    alternativeDays: candidates.filter(d => d !== selected).map(d => d.days).sort((a, b) => a - b)};
}

function marketGap(hours){
  if(hours<1/60)return 'менее минуты';
  if(hours<1)return dec(hours*60)+' мин';
  return hours<48?dec(hours)+' ч':dec(hours/24)+' дн.';
}
function renderTradePlan(report) {
  const plan = tradePlan(report);
  const ready = ['ready', 'estimate', 'historical'].includes(plan.status);
  const estimated = plan.source === 'observed_sales';
  const rate=plan.turnover?.sales_per_day??(plan.records&&plan.history_days?plan.records/plan.history_days:null);
  const holding = estimated ? (plan.recent_sample?dec(plan.records)+' сделок':rate!=null?'≈ '+dec(rate)+' сделок/день':'Нет оценки частоты') : ready&&plan.days ? plan.days+' дней' : 'Не определён';
  let html = `<section class="report-block trade-plan ${ready ? 'trade-plan-ready' : 'trade-plan-empty'}" aria-label="Цена покупки, цель продажи и основание расчёта"><h3>${estimated?'ПОКУПКА · ПРОДАЖА · ОБОРОТ':'ПОКУПКА · ПРОДАЖА · ПРОГНОЗ'}</h3>`;
  html += `<div class="trade-plan-grid"><div class="trade-plan-cell entry"><span>ИСКАТЬ ВЫКУП ДО</span><strong>${ready ? money(plan.entry) : '—'}</strong><small>Цена выкупа за штуку. Комиссия и нужный доход уже учтены.</small></div>`;
  html += `<div class="trade-plan-cell exit"><span>ЦЕЛЕВАЯ ЦЕНА ПРОДАЖИ</span><strong>${ready ? '≈ ' + money(plan.target) : '—'}</strong><small>За единицу · до вычета комиссии</small></div>`;
  html += `<div class="trade-plan-cell holding"><span>${estimated ? 'ЧАСТОТА ПРОДАЖ' : 'ГОРИЗОНТ ПРОГНОЗА'}</span><strong>${holding}</strong><small>${estimated ? (plan.recent_sample?'В полученном срезе за '+marketGap(plan.observed_hours||0)+'; срок своего лота неизвестен':'Срок продажи вашего лота не определён') : ready ? 'Ориентир цены на '+esc(plan.date) : 'Нет достаточного расчёта'}</small></div></div>`;
  if (ready && estimated) {
    const current = plan.current_within_entry === true ? 'Лот из снимка проходит ценовой порог.' : plan.current_within_entry === false ? 'Текущий сопоставимый лот дороже порога — ждать снижения.' : 'Сопоставимого лота в снимке нет — ориентир для отслеживания.';
    html += `<p class="trade-plan-summary"><b>${esc(current)}</b> При покупке за ${money(plan.entry)} и продаже за ${money(plan.target)}: ≈ ${money(plan.net_profit_at_entry)} после комиссии за единицу.</p>`;
    if(plan.recent_sample)html+=`<p><b>Свежая частичная выборка</b> · ${dec(plan.records)} продаж / ${dec(plan.units)} шт. · ${esc(when(plan.first_sale))} — ${esc(when(plan.last_sale))} · время компьютера.</p>`;
    else if(!plan.half_life_hours) html += `<p><b>Основа: ${plan.complete ? 'последние '+plan.history_days+' дней' : 'частичная история за '+plan.history_days+' дней'}</b> · ${esc(plan.period_start)} — ${esc(plan.period_end)} UTC · <b>${plan.records} сделок / ${dec(plan.units)} шт.</b> · ${plan.observed_days} дней с продажами.</p>`;
    const gaps=plan.turnover;
    if(gaps?.gap_low_hours!=null)html+=`<p class="fine">Между рыночными сделками: обычно ${marketGap(gaps.gap_low_hours)} — ${marketGap(gaps.gap_high_hours)}. Это интервал завершённых сделок по сопоставимым продажам, а не время ожидания своего лота.</p>`;
    html += `<details class="plan-formula"><summary>Как рассчитаны цены и срок</summary><p class="fine">${esc(plan.basis)} ${esc(plan.holding_basis)}</p></details>`;
    if (!plan.complete && !plan.recent_sample) html += '<p class="trade-plan-no-signal">Ни один полный период 90 / 30 / 14 дней не подошёл. Ориентир предварительный, по доступным полным дням.</p>';
    if (plan.stale) html += '<p class="trade-plan-no-signal">Исторические ориентиры: снимок лотов старше 30 минут. Перед покупкой обновите сканирование.</p>';
  } else if (ready) {
    html += `<p>Разброс: <b>${money(plan.low)} — ${money(plan.high)}</b>. При входе за ${money(plan.entry)}: <b class="positive">≈ ${money(plan.net_profit_at_entry)}</b> после комиссии за единицу.</p><p class="fine">Срок прогноза цены; продажа к этой дате не гарантирована. ${plan.stale?'Снимок лотов устарел — обновите перед покупкой.':''}</p><details><summary>Основа прогноза</summary><p>${esc(plan.basis)} ${esc(plan.holding_basis)} Проверок: ${plan.validation_windows??'—'}; ошибка на прошлых датах: ${dec(plan.error_pct,'%')}.</p></details>`;
  }
  else html += `<p class="trade-plan-no-signal">${esc(plan.reason)}</p>`;
  return html + '</section>';
}

function renderCurrentAssessment(report){
  const a=report.current_assessment;
  if(!a)return '';
  const labels={favorable:'Покупка проходит расчётный порог',borderline:'Прибыль возможна, но запас ниже ориентира',expensive:'Покупка по этой цене не оправдана',unavailable:'Пока нельзя оценить покупку'};
  const color=a.status==='favorable'?'positive':a.status==='expensive'?'negative':'';
  const stale=tradePlan(report).stale;
  return `<section class="report-block"><h3>ОПРАВДАНА ЛИ ПОКУПКА ПО ТЕКУЩЕЙ ЦЕНЕ?</h3><p class="assessment-value ${color}">${stale?'Снимок устарел — обновите сканирование':esc(labels[a.status]||'Нет оценки')}</p><div class="assessment-grid"><div>Медиана ${a.count} самых дешёвых сопоставимых лотов<br><b>${money(a.current_price)}</b> / шт.</div><div>Прибыль после комиссии при текущей цели<br><b class="${a.net_profit>=0?'positive':'negative'}">${money(a.net_profit)}</b> / шт. · ${dec(a.net_roi_pct,'%')}</div></div><p>${esc(a.reason)}</p><p class="fine">Цены лотов: ${(a.prices||[]).map(money).join(' · ')||'—'}. Оценка по снимку и ${a.basis==='validated_forecast'?'проверенному прогнозу':'историческому ориентиру'}. Факт прибыли появится только после продажи.</p></section>`;
}
function renderSaleScenarios(report){
  const rows=report.sale_scenarios||[];
  if(!rows.length)return '';
  const p=report.trade_plan, c=p.competition||{}, v=p.validation||{};
  const stale=tradePlan(report).stale;
  let html='<section class="report-block"><h3>ТРИ СЦЕНАРИЯ ПРОДАЖИ · ТЕКУЩИЙ РЫНОК</h3><p class="fine">Цены за единицу до комиссии. Скорость продажи неизвестна; повышенная цель может потребовать большего ожидания.</p>';
  if(stale)html+='<p class="notice">Снимок лотов устарел — обновите перед сравнением с текущим рынком.</p>';
  html+='<div class="scenario-grid">'+rows.map(r=>`<div class="scenario-cell ${r.kind==='regular'?'scenario-main':''}"><span>${esc(r.label)}</span><strong>${r.available?'≈ '+money(r.target):'Не подтверждена'}</strong>${r.available?`<p>Покупать до <b>${money(r.entry)}</b></p><p>При входе по пределу: <b class="positive">+${money(r.net_profit_at_entry)}</b> после комиссии.</p>${r.current_price!=null?`<p>При покупке за ${money(r.current_price)}: <b class="${r.net_profit_current>=0?'positive':'negative'}">${money(r.net_profit_current)}</b> · ${dec(r.net_roi_current,'%')}.</p>`:'<p class="fine">Для оценки текущего входа мало сопоставимых лотов.</p>'}`:''}<small>${esc(r.basis)}</small></div>`).join('')+'</div>';
  html+=`<p>Основа: <b>${p.records} сделок / ${dec(p.units)} шт.</b> из последних ${p.window_hours} ч.; ${esc(when(p.first_sale))} — ${esc(when(p.last_sale))}. Полученная история может быть неполной.</p>`;
  html+=`<p>Конкуренция в снимке: <b>${c.lots??0} лотов / ${dec(c.units??0)} шт.</b>; дешевле обычной цели — ${c.below_target??0} лотов / ${dec(c.units_below_target??0)} шт. ${c.cheap_three_median!=null?'В расчёте текущего входа — медиана трёх дешёвых: '+money(c.cheap_three_median)+'.':''}</p>`;
  if(c.pressure)html+='<p class="notice">Много полученных предложений дешевле обычной цели. Цель по истории может потребовать пересмотра при дальнейшей конкуренции.</p>';
  html+=`<details><summary>Формула и проверка на истории</summary><p>${esc(p.basis)}</p><p>Обычная медиана сделок: ${money(p.median)}; средняя по штукам: ${money(p.unit_weighted_mean)}; с весом по давности: ${money(p.q50)}.</p>`;
  html+=v.checked?`<p>${v.windows} проверок на прошлых датах. Ошибка цены (WAPE): новая формула ${dec(v.weighted_wape,'%')}, прежняя ${dec(v.legacy_wape,'%')}. ${v.weighted_wape>v.legacy_wape?'Новая формула в этой выборке не точнее прежней.':'Это результат на полученной выборке, без обещания будущей точности.'}</p>`:'<p>Проверок на прошлых датах недостаточно. Преимущество новой формулы по точности не подтверждено.</p>';
  return html+`<p class="fine">${esc(v.basis||'Проверка относится к цене, а не к сроку продажи или заработку.')}</p></details></section>`;
}
function renderFuturePrices(report){
  const rows=report.future_prices||[], modeled=rows.filter(r=>r.price&&r.basis!=='historical_level'&&r.basis!=='unavailable');
  const checked=modeled.filter(r=>r.checked), shown=checked.length?checked:modeled;
  const flat=(modeled.length>=2&&new Set(modeled.map(r=>Math.round(r.price))).size===1)||(checked.length>=2&&new Set(checked.map(r=>Math.round(r.price))).size===1);
  const view=report.forecast_summary||{kind:!modeled.length?'unavailable':flat?'flat':checked.length?'varying':'unverified',price:flat?shown[0].price:null,checked:!!checked.length,checked_days:checked.map(r=>r.days),unverified_days:rows.filter(r=>!r.checked).map(r=>r.days)};
  let html='<section class="report-block"><h3>ПРОГНОЗ ЦЕНЫ · 7 / 14 / 60 / 90 ДНЕЙ</h3>';
  if(['unavailable','unverified'].includes(view.kind))return html+`<p>${esc(view.reason||'Для подтверждённого прогноза по срокам нужна более длинная история.')}</p><button class="secondary" data-deepen="${esc(report.item.id)}">Углубить историю</button></section>`;
  if(view.kind==='flat'){
    html+=`<div class="forecast-flat"><span>БАЗОВЫЙ СЦЕНАРИЙ · ОДИН УРОВЕНЬ ПО СРОКАМ</span><strong>≈ ${money(view.price)}</strong><p>Изменение цены по срокам не подтверждено. ${view.checked?'Проверены сроки: '+view.checked_days.join(' / ')+' дней.':'Сценарий моделей без достаточной проверки на прошлых датах.'}</p></div>`;
    if(checked.length)html+='<details><summary>Проверки по срокам</summary>'+table(['Срок','Ориентир разброса','Ошибка цены','Проверок'],checked.map(r=>[r.days+' дней',money(r.low)+' — '+money(r.high),dec(r.error_pct,'%'),r.validation_windows]))+'</details>';
  }else html+='<div class="future-grid">'+checked.map(r=>`<div class="future-cell"><span>Через ${r.days} дней · ${esc(r.date)}</span><strong>≈ ${money(r.price)}</strong><small>За 1 шт., до комиссии</small><b>${money(r.low)} — ${money(r.high)}</b><em>Проверен на прошлых датах · ${r.validation_windows} проверок</em><small>Ошибка цены: ${dec(r.error_pct,'%')}</small><small>${r.entry?'Брать до '+money(r.entry):'Порог не подтверждён'}</small></div>`).join('')+'</div>';
  if(view.unverified_days?.length)html+=`<p class="fine">Не подтверждены сроки: ${view.unverified_days.join(' / ')} дней. Отдельные ценовые рекомендации для них не показаны.</p>`;
  return html+'<p class="fine">Разброс — ориентир по прошлым ошибкам; вероятность попадания не откалибрована. Горизонт цены не определяет срок продажи своего лота.</p></section>';
}
function renderPurchaseTiming(report){
  const entries=[['purchase_timing','КОГДА ИСКАТЬ ДЕШЕВЛЕ','discount_pct','дешевле','lower_days'],['sale_timing','КОГДА ПРОДАВАЛОСЬ ДОРОЖЕ','premium_pct','дороже','higher_days']];
  const rows=entries.filter(([key])=>report[key]);
  if(!rows.length)return '';
  const hour=h=>String(h).padStart(2,'0')+':00';
  let html='<section class="report-block"><h3>ЧАСЫ ПОКУПКИ И ПРОДАЖИ ПО ИСТОРИИ</h3><div class="timing-grid">';
  for(const [key,title,effect,word,count] of rows){
    const t=report[key];html+=`<div class="timing-cell"><h4>${title}</h4>`;
    if(t.status==='observed'){
      const b=t.best;
      html+=`<div class="timing-window">${hour(b.start_hour)}–${hour(b.end_hour)}</div><p>${esc(t.timezone)} · примерно на <b>${dec(b[effect],'%')} ${word}</b> остальных часов того же дня.</p><small>Повторялось в ${b[count]} из ${b.paired_days} сравнимых дней · ${b.records} сделок в окне.</small>`;
    }else html+=`<p>${esc(t.reason)}</p><small>Часовой пояс: ${esc(t.timezone)}.</small>`;
    html+='</div>';
  }
  const t=report.purchase_timing||report.sale_timing;
  html+=`</div><details><summary>Что означают эти часы</summary><p>Это время завершённых сделок. История не показывает, когда появился дешёвый лот, и не гарантирует продажу в дорогом окне. Сравниваются часы одного дня; эффект должен повторяться в обеих половинах истории.</p><p>${t.records} сделок · период ${t.history_days??'—'} дней · ${esc(t.timezone)}.${t.fixed_offset_fallback?' Использовано смещение часов компьютера, без исторических переходов летнего времени.':''}</p></details></section>`;
  return html;
}
function renderBriefing(report){
  const b=report.briefing;if(!b)return '';
  const stale=tradePlan(report).stale;
  return `<section class="report-block short-briefing"><h3>КОРОТКИЙ ВЫВОД</h3><p class="assessment-value ${!stale&&b.verdict==='consider'?'positive':''}">${stale?'Обновить снимок лотов':esc(b.label)}</p>${report.local_explanation?'':`<p>${esc(b.why)}</p><p class="fine">${esc(b.risk)}</p>`}</section>`;
}

function renderHistoryOverview(report){
  const a=report.recent_activity;if(!a)return '';
  let html='<section class="report-block history-overview"><h3>ИСТОРИЯ ПРОДАЖ · ПОЛУЧЕННАЯ ВЫБОРКА</h3>';
  for(const note of report.history_notes||[])if(note.startsWith('История не обновилась')||note.startsWith('Последний ответ API без продаж'))html+=`<p class="notice">${esc(note)}</p>`;
  if(a.records){
    html+=`<p><b>${dec(a.records)} продаж / ${dec(a.units)} шт.</b> из последних ${a.hours} ч. · медиана <b>${money(a.median)}</b> / шт. · диапазон ${money(a.min)} — ${money(a.max)}.</p><p class="fine">Время записей: ${esc(when(a.first))} — ${esc(when(a.last))}. Это полученная часть истории, а не все продажи рынка.</p>`;
  }else html+='<p>В полученной выборке за последние 48 часов сопоставимых продаж нет.</p>';
  const mismatch=a.selection==='most_observed_history_without_matching_lots';
  if(mismatch)html+='<p class="notice">Продажи есть, но характеристики истории и текущих лотов не совпали. История показана отдельно; текущий вход по этим лотам не оценивается.</p>';
  html+=`<details><summary>Что загружено и отобрано</summary><p>Последняя загрузка API: ${a.received} записей. В архиве: ${a.archive_records}. Сопоставимых после отбора: ${a.matching_records}. Полных дней для моделей: ${report.series_days}.</p></details></section>`;
  return html;
}
