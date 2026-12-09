const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
  constructor() {
    this.value = '';
    this.checked = false;
    this.hidden = false;
    this.events = {};
  }
  addEventListener(type, handler) { this.events[type] = handler; }
  querySelectorAll() { return []; }
  checkValidity() { return true; }
}
const nodes = new Map(), calls = [], toasts = [];
const $ = id => {
  if (!nodes.has(id)) nodes.set(id, new Element());
  return nodes.get(id);
};
const state = {
  region: 'RU', secondary_connected: true,
  boost: {enabled:true, running:true, threshold:50, alerts:[], alert_count:0},
  fast: {enabled:false, active:false, new_count:0}, groups:[],
};
const context = vm.createContext({
  $, state, money:String, dec:String, wholeInput:String,
  esc:value=>String(value).replace(/[<>&"]/g, c=>({'<':'&lt;','>':'&gt;','&':'&amp;','"':'&quot;'}[c])),
  when:String, itemName:item=>item.name,
  localStorage:{getItem:()=>null},
  openAnalysis:async (id, options)=>calls.push([id,{...options}]),
  toast:message=>toasts.push(message),
});
vm.runInContext(fs.readFileSync('files/web/market-assistant.js','utf8'),context);
vm.runInContext('setupMarketAssistant()',context);
const card = {
  item:{id:'boostitem',name:'Предмет буста'}, region:'EU', quantity:7,
  time:'2026-11-22T10:00:00Z', checked_at:'2026-11-22T10:00:00Z', stale:true,
};
state.boost.alerts = [card];
vm.runInContext('renderBoost()', context);
assert.match($('boost-results').innerHTML, /Давно не подтверждалось свежими данными/);
assert.match($('boost-results').innerHTML, /2026-11-22T10:00:00Z/);
card.validation_error = 'API <failed>';
vm.runInContext('renderBoost()', context);
assert.match($('boost-results').innerHTML, /Актуальность не подтверждена: API &lt;failed&gt;/);
assert.doesNotMatch($('boost-results').innerHTML, /Давно не подтверждалось/);
delete card.validation_error;
card.stale = false;
vm.runInContext('renderBoost()', context);
assert.doesNotMatch($('boost-results').innerHTML, /selection-warning/);
vm.runInContext('renderFeedControls()', context);
state.fast.new_count = 1;
vm.runInContext('renderFeedControls()', context);
assert.equal(toasts.length, 0);
(async () => {
  await $('boost-results').onclick({target:{closest:()=>({dataset:{boostAnalysis:'boostitem',boostRegion:'EU'}})}});
  assert.deepEqual(calls, [['boostitem',{region:'EU',refresh_if_stale:true}]]);
  console.log('Boost stale/error warnings, escaping, stopped-search toast gate and analysis refresh flag: OK');
})().catch(error=>{console.error(error);process.exitCode=1;});
