'use strict';
let watchStructure = '', watchAlertsKey = '';
let watchLiveKeys = null;
let watchPickerInitialized=false;
const watchHitsContent = new WeakMap();

let watchGroupsKey='', watchPickerRegion='', watchChoiceItems=[], watchChoiceRequest=0;
const watchPicked=new Map();
async function bulkWatch(ids,region){
  if(!ids.length){toast('Сначала выберите предметы.');return;}
  try{
    const result=await api('/api/watch-add-many',{ids,region});
    await poll();tab('watch');toast(result.added?'Добавлено: '+result.added+'. Задайте условия на карточках.':'Эти предметы уже есть в отслеживании.');
    watchPicked.clear();renderWatchChoices();
  }catch(error){toast(error.message);}
}
function renderWatchChoices(){
  const q=$('watch-search').value.trim().toLocaleLowerCase('ru-RU');
  const items=watchChoiceItems.filter(x=>!q||x.name.toLocaleLowerCase('ru-RU').includes(q)||x.id.toLowerCase().includes(q));
  $('watch-picker-count').textContent=watchPicked.size+' выбрано';$('watch-picker-add').disabled=!watchPicked.size;
  $('watch-choices').innerHTML=items.map(item=>`<label class="watch-choice ${watchPicked.has(item.id)?'selected':''}"><input type="checkbox" data-watch-pick="${esc(item.id)}" ${watchPicked.has(item.id)?'checked':''}><img loading="lazy" src="/image/${encodeURIComponent(item.id)}?realm=${esc(item.realm||'')}" alt="">${itemName(item)}</label>`).join('')||'<p class="fine">'+($('watch-group').value?'Предметов по этому поиску нет.':'Выберите категорию для добавления предметов.')+'</p>';
}
async function loadWatchChoices(){
  const group=$('watch-group').value,region=state?.region,request=++watchChoiceRequest;
  watchChoiceItems=[];renderWatchChoices();if(!group)return;
  try{
    const data=await api('/api/watch-choices?group='+encodeURIComponent(group));
    if(request!==watchChoiceRequest||region!==state?.region)return;
    watchChoiceItems=data.items;renderWatchChoices();
  }catch(error){if(request===watchChoiceRequest)toast(error.message);}
}
function watchImage(item,region){
  const realm=item.realm||(region==='RU'?'ru':'global');
  return `<img class="watch-item-image" loading="lazy" src="/image/${encodeURIComponent(item.id)}?realm=${encodeURIComponent(realm)}" alt="${esc(item.name)}">`;
}

function watchAnalysisButton(item, region) {
  return `<button type="button" class="secondary watch-analysis" data-watch-analysis="${esc(item.id)}" data-watch-region="${esc(region)}" aria-label="Анализ: ${esc(item.name)}">Анализ ↗</button>`;
}

async function addWatch(id, region) {
  try {
    await api('/api/watch-add', {id, region});
    await poll();
    tab('watch');
    toast('Предмет добавлен. Задайте условия и нажмите «Отслеживать».');
  } catch(error) {toast(error.message);}
}

function renderWatch(watch) {
  if (!watch) return;
  const liveKeys = new Set((watch.alerts||[]).map(a=>JSON.stringify([a.time,a.region,a.item.id,a.kind,a.lot.fingerprint,a.lot.unit_price])));
  if (watchLiveKeys) {
    const fresh = (watch.alerts||[]).filter(a=>!watchLiveKeys.has(JSON.stringify([a.time,a.region,a.item.id,a.kind,a.lot.fingerprint,a.lot.unit_price])));
    if (fresh.length) {
      const last = fresh[fresh.length-1];
      toast('Отслеживание · '+last.item.name+' · '+money(last.lot.unit_price)+'/шт. · '+(last.kind==='minimum_price'?'Достигнут порог минимума.':'Новые подходящие лоты.'));
    }
  }
  watchLiveKeys = liveKeys;
  const rules = watch.rules || [];
  if(!watchPickerInitialized){$('watch-add-details').open=!rules.length;watchPickerInitialized=true;}
  if(watchPickerRegion!==state.region){watchPickerRegion=state.region;watchPicked.clear();watchChoiceItems=[];++watchChoiceRequest;}
  const groupsKey=JSON.stringify((state.groups||[]).map(x=>[x.id,x.name]))+state.region;
  if(groupsKey!==watchGroupsKey){
    watchGroupsKey=groupsKey;const old=$('watch-group').value;
    $('watch-group').innerHTML='<option value="">Выберите категорию…</option>'+(state.groups||[]).map(x=>`<option value="${esc(x.id)}">${esc(x.name)}</option>`).join('');
    $('watch-group').value=(state.groups||[]).some(x=>x.id===old)?old:'';
    loadWatchChoices();
  }
  $('watch-active').textContent = watch.active || 0;
  $('watch-stop-all').disabled = !watch.active;
  let text = watch.error || (watch.active ? `Отслеживается: ${watch.active}. Проверки идут последовательно; интервал считается после завершения проверки предмета.` : 'Отслеживание остановлено. Сохранённых предметов: ' + rules.length + '.');
  if (watch.retry_at) text += ' API ограничил запросы. Общая пауза до ' + when(watch.retry_at) + '.';
  if (watch.notifications?.error) text += ' ' + watch.notifications.error;
  $('watch-status').textContent = text;
  const structure = JSON.stringify(rules.map(r=>[r.key,r.item,r.params,r.variant,r.suggested_price]));
  if (structure !== watchStructure) {
    const drafts=new Map();
    for(const form of $('watch-rules').querySelectorAll('form[data-watch-form][data-dirty="true"]'))drafts.set(form.dataset.key,[...form.elements].filter(x=>x.name).map(x=>({name:x.name,value:x.value,checked:x.checked})));
    const expanded=new Set([...$('watch-rules').querySelectorAll('[data-watch-detail][open]')].map(x=>x.dataset.watchDetail));
    watchStructure = structure;
    $('watch-rules').innerHTML = rules.length ? rules.map(r=>{
      const p = r.params || {price_direction:'below',max_unit:Math.floor(r.suggested_price||0),max_total:Math.floor(r.suggested_price||0),max_total_linked:true,min_amount:1,max_amount:1000000000,interval:60,pages:3,use_variant:false};
      const field = (name,label,min,max,step=1) => `<label>${label}<input name="${name}" type="number" min="${min}" max="${max}" value="${esc(wholeInput(p[name]??0))}" step="${step}" required></label>`;
      return `<article class="watch-rule"><div class="section-line">${watchImage(r.item,r.region)}<div>${itemName(r.item,'h3')}<small>${esc(r.region)} · ${esc(r.item.id)}</small></div><button class="text-button" data-watch-remove="${esc(r.key)}">Удалить</button></div>
      <form data-watch-form="true" data-key="${esc(r.key)}"><label class="check"><input name="lot_alert" type="checkbox" ${p.lot_alert!==false?'checked':''}> Новые лоты по условиям</label>
      <div class="watch-fields"><label>Цена за штуку<select name="price_direction"><option value="below" ${p.price_direction!=='above'?'selected':''}>Не выше порога</option><option value="above" ${p.price_direction==='above'?'selected':''}>Не ниже порога</option></select></label>${field('max_unit','Порог за 1 шт., ₽',0,1000000000000000)}</div>
      <div class="watch-minimum">${field('minimum_alert_price','Отдельный сигнал: минимум ≤, ₽/шт.',0,1000000000000000)}<small>0 — выключено · независимо от условий новых лотов</small></div>
      <details class="watch-advanced" data-watch-detail="${esc(r.key)}:advanced"><summary>Дополнительные условия</summary><label class="check"><input name="max_total_linked" type="checkbox" ${(p.max_total_linked??(Number(p.max_total)===Number(p.max_unit)))?'checked':''}> Предел всего лота равен порогу за 1 шт.</label><div class="watch-fields">${field('max_total','Весь лот не дороже, ₽',0,1000000000000000)}${field('min_amount','Количество от',1,1000000000)}${field('max_amount','Количество до',1,1000000000)}${field('interval','Пауза проверок, секунд',15,3600)}${field('pages','Страниц за проверку',1,5)}</div><label class="check"><input name="use_variant" type="checkbox" ${p.use_variant?'checked':''} ${r.variant&&r.variant!=='{}'?'':'disabled'}> Только вариант из разбора</label><p class="variant-hint">Без этой галочки проверяются любые характеристики и заточка. Для точного варианта добавьте предмет из его разбора. Ограничения количества и стоимости действуют только для новых лотов; отдельный минимум проверяется независимо.</p></details>
      <small class="watch-draft-note" hidden>Условия изменены — примените их кнопкой ниже.</small><div class="dialog-actions"><button id="watch-start-${esc(r.key)}" type="submit" class="primary">Отслеживать</button><button id="watch-pause-${esc(r.key)}" type="button" class="secondary" data-watch-pause="${esc(r.key)}">Остановить</button>${watchAnalysisButton(r.item,r.region)}</div></form>
      <div id="watch-runtime-${esc(r.key)}" class="watch-runtime"></div><div id="watch-minimum-${esc(r.key)}" class="fine"></div>
      <details class="watch-diagnostics" data-watch-detail="${esc(r.key)}:meta"><summary>Проверки и состояние</summary><div id="watch-meta-${esc(r.key)}" class="watch-meta"></div></details>
      <details id="watch-hit-detail-${esc(r.key)}" class="watch-hit-detail" data-watch-detail="${esc(r.key)}:hits" hidden><summary>Подходящие лоты · <span id="watch-hit-count-${esc(r.key)}">0</span></summary><div id="watch-hits-${esc(r.key)}" class="watch-hits"></div></details></article>`;
    }).join('') : '<div class="empty"><h3>Добавьте предметы</h3><p>Выберите категорию и названия выше либо добавьте отмеченные карточки из каталога. Само добавление не запускает API.</p></div>';
    for(const detail of $('watch-rules').querySelectorAll('[data-watch-detail]'))if(expanded.has(detail.dataset.watchDetail))detail.open=true;
    for(const form of $('watch-rules').querySelectorAll('form[data-watch-form]')){const draft=drafts.get(form.dataset.key);if(!draft)continue;for(const field of draft){const input=form.elements.namedItem(field.name);if(input){input.value=field.value;input.checked=field.checked;}}form.dataset.dirty='true';form.querySelector('.watch-draft-note').hidden=false;}
  }
  for (const r of rules) {
    $('watch-start-'+r.key).textContent = r.enabled ? 'Применить условия' : 'Отслеживать';
    $('watch-pause-'+r.key).disabled = !r.enabled;
    $('watch-runtime-'+r.key).textContent = r.status;
    $('watch-runtime-'+r.key).classList.toggle('running',Boolean(r.enabled));
    $('watch-meta-'+r.key).textContent = `Последняя проверка: ${when(r.checked)} · Следующая не раньше: ${r.enabled?when(r.next_check):'—'} · Запросов за всё время: ${r.calls||0}. ${r.note||''}`;
    const minimum = $('watch-minimum-'+r.key);
    minimum.textContent = r.params?.minimum_alert_price && r.observed_minimum != null
      ? `Минимум по последней выборке: ${dec(r.observed_minimum, ' ₽/шт.')} · порог ${dec(r.params.minimum_alert_price, ' ₽/шт.')}`
      : '';
    const lots = (r.matches||[]).filter(x=>Date.parse(x.end)>Date.now());
    $('watch-hit-detail-'+r.key).hidden=!lots.length;$('watch-hit-count-'+r.key).textContent=lots.length;
    const hits = $('watch-hits-'+r.key);
    const content = lots.length ? '<p class="fine">Подходящие лоты последней проверки; наличие могло измениться:</p>'+
      table(['За единицу','Весь лот','Количество','Окончание','Разбор'],lots.map(l=>[
        money(l.unit_price),money(l.total_price),dec(l.amount),esc(when(l.end)),watchAnalysisButton(r.item,r.region)
      ]))+renderStackPrices(r.item,lots[0]) : '';
    if (watchHitsContent.get(hits) !== content) {
      hits.innerHTML = content;
      watchHitsContent.set(hits, content);
    }
  }
  const alertsKey = JSON.stringify(watch.alerts || []);
  if (alertsKey !== watchAlertsKey) {
    watchAlertsKey = alertsKey;
    $('watch-alerts').innerHTML = (watch.alerts||[]).length ? table(['Когда найден','Предмет / регион','За единицу','Количество','Сигнал','Windows','Разбор'],[...(watch.alerts||[])].reverse().map(a=>[esc(when(a.time)),watchImage(a.item,a.region)+itemName(a.item)+'<br><small>'+esc(a.region)+'</small>',money(a.lot.unit_price),dec(a.lot.amount),a.kind==='minimum_price'?'Достигнут минимум ≤ '+dec(a.threshold,' ₽/шт.'):'Новых лотов: '+dec(a.new_count),a.windows_accepted===true?'Принято':a.windows_accepted===false?'Не подтверждено':'—',watchAnalysisButton(a.item,a.region)])) : '<p>Сигналов пока нет.</p>';
  }
}

function setupWatch() {
  $('watch-panel').addEventListener('click', async event => {
    const button = event.target.closest('[data-watch-analysis]');
    if (!button) return;
    await openAnalysis(button.dataset.watchAnalysis, {region: button.dataset.watchRegion, from_watch: true});
  });
  $('watch-rules').addEventListener('input',event=>{const form=event.target.closest('[data-watch-form]');if(form){
    const linked=form.elements.namedItem('max_total_linked'),unit=form.elements.namedItem('max_unit'),total=form.elements.namedItem('max_total');
    if(event.target===total)linked.checked=false;
    if(linked.checked&&(event.target===unit||event.target===linked))total.value=unit.value;
    form.dataset.dirty='true';form.querySelector('.watch-draft-note').hidden=false;
  }});
  $('watch-group').addEventListener('change',()=>{ $('watch-search').value='';loadWatchChoices(); });
  $('watch-search').addEventListener('input',renderWatchChoices);
  $('watch-choices').addEventListener('change',event=>{
    const id=event.target.dataset.watchPick;if(!id)return;
    if(event.target.checked){
      if(watchPicked.size>=20){event.target.checked=false;toast('За один раз можно выбрать до 20 вещей.');return;}
      const item=watchChoiceItems.find(x=>x.id===id);if(item)watchPicked.set(id,item);
    }else watchPicked.delete(id);
    renderWatchChoices();
  });
  $('watch-picker-add').addEventListener('click',()=>bulkWatch([...watchPicked.keys()],state.region));
  $('notification-test').addEventListener('click',async()=>{
    try {await api('/api/notification-test',{});toast('Windows приняла уведомление. Если баннера нет, проверьте настройки уведомлений и «Фокусировку внимания».');await poll();}
    catch(error){toast(error.message);}
  });
  $('watch-stop-all').addEventListener('click',()=>api('/api/watch-pause',{}).then(poll).catch(e=>toast(e.message)));
  $('watch-rules').addEventListener('submit',async event=>{
    const form=event.target.closest('[data-watch-form]');if(!form)return;event.preventDefault();
    if(!state?.secondary_connected){$('credential-profile').value='secondary';$('client-id').value=state.api_profiles?.secondary?.client_id||'';$('credentials').showModal();return;}
    const payload={key:form.dataset.key};
    for(const key of ['max_unit','max_total','minimum_alert_price','min_amount','max_amount','interval','pages'])payload[key]=Number(form.querySelector('[name="'+key+'"]').value);
    payload.max_total_linked=form.elements.namedItem('max_total_linked').checked;
    if(payload.max_total_linked)payload.max_total=payload.max_unit;
    payload.lot_alert=form.querySelector('[name="lot_alert"]').checked;
    payload.price_direction=form.querySelector('[name="price_direction"]').value;
    payload.use_variant=form.querySelector('[name="use_variant"]').checked;
    try{await api('/api/watch-start',payload);form.dataset.dirty='';form.querySelector('.watch-draft-note').hidden=true;await poll();toast('Отслеживание запущено. Программу оставь работающей.');}
    catch(error){toast(error.message);}
  });
  $('watch-rules').addEventListener('click',async event=>{
    const pause=event.target.closest('[data-watch-pause]'),remove=event.target.closest('[data-watch-remove]');
    if(!pause&&!remove)return;
    try{await api(pause?'/api/watch-pause':'/api/watch-remove',{key:pause?pause.dataset.watchPause:remove.dataset.watchRemove});await poll();}
    catch(error){toast(error.message);}
  });
}
