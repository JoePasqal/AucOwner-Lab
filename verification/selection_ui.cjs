const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

class Element {
  constructor() {this.value='';this.checked=false;this.hidden=false;this.events={};}
  addEventListener(type, handler) {this.events[type]=handler;}
  querySelectorAll() {return [];}
  checkValidity() {return true;}
}
const nodes=new Map();
const $=id=>{if(!nodes.has(id))nodes.set(id,new Element());return nodes.get(id);};
const money=value=>Number.isFinite(value)?value.toLocaleString('ru-RU')+' ₽':'—';
const esc=value=>String(value??'').replace(/[<>&"]/g,c=>({'<':'&lt;','>':'&gt;','&':'&amp;','"':'&quot;'}[c]));
const state={region:'RU',trades:{open:[]},groups:[]};
const saved=new Map([['aucowner.market-filters',JSON.stringify({
  buy:{order:'per_day',minimum:'10000'},sell:{order:'activity'},
})]]);
const context=vm.createContext({
  $, state, preciseMoney:money, dec:String, wholeInput:String, esc,
  when:String, itemName:item=>esc(item.name),
  localStorage:{getItem:key=>saved.get(key)||null,setItem:(key,value)=>saved.set(key,value)},
});
vm.runInContext(fs.readFileSync('files/web/market-assistant.js','utf8'),context);
vm.runInContext('setupMarketAssistant()',context);
assert.equal($('opportunities-order').value,'per_day');
assert.equal($('opportunities-undercut').value,'1');
$('opportunities-undercut').value='2';
vm.runInContext('saveMarketPrefs()',context);
assert.equal(JSON.parse(saved.get('aucowner.market-filters')).buy.undercut,'2');
vm.runInContext("marketDirection='sell';showMarketPrefs()",context);
assert.equal($('opportunities-order').value,'activity');
assert.equal($('opportunities-undercut').value,'1');
assert.equal($('opportunities-undercut').hidden,false);
const row={
  item:{id:'sample',name:'Предмет'},lot:{unit_price:100000},
  investment:315000,lots_count:3,quantity:3,target:150000,profit:112500,profit_unit:37500,
  roi:35.7,fee:5,low_resale:true,regular:false,recent:6,activity:3,
  expected_days:1.5,profit_per_day:75000,preliminary:true,warnings:['История <частичная>'],
  history_complete:false,competition:4,expires_at:new Date(Date.now()+60000).toISOString(),
};
context.row=row;
const card=direction=>vm.runInContext('selectionCard(row,'+JSON.stringify(direction)+',"RU")',context);
let html=card('buy');
assert.match(html,/Купить 3 лотов: суммарно/);
assert.match(html,/315[\s\u00a0]000 ₽/);
assert.match(html,/Несколько лотов: продажа займёт больше времени/);
assert.match(html,/≈ 1,5 дн. до продажи/);
assert.match(html,/Прибыль в сутки/);
assert.match(html,/НИЗКАЯ ВЕРОЯТНОСТЬ ПЕРЕПРОДАЖИ/);
assert.match(html,/Редкий или нерегулярный предмет/);
assert.match(html,/Мало сделок за 48 ч/);
assert.match(html,/История &lt;частичная&gt;/);
html=card('sell');
assert.match(html,/НИЗКАЯ ВЕРОЯТНОСТЬ ПЕРЕПРОДАЖИ/);
assert.match(html,/≈ 1,5 дн. до продажи/);
assert.doesNotMatch(html,/Купить 3 лотов|Несколько лотов/);
row.lots_count=1;row.regular=true;row.low_resale=false;row.expected_days=null;row.profit_per_day=null;
html=card('buy');
assert.match(html,/Срок продажи не оценён/);
assert.doesNotMatch(html,/НИЗКАЯ ВЕРОЯТНОСТЬ|Несколько лотов/);
row.low_resale=true;row.expected_days=.0001;
assert.match(card('buy'),/менее 0,01 дн/);
vm.runInContext("marketDirection='buy'",context);
context.data={region:'RU',direction:'buy',items:[row,{...row,item:{id:'other',name:'Другой'},low_resale:false}],
  stats:{assessed:2,filtered:0},unrated:[]};
vm.runInContext('renderOpportunities(data)',context);
assert.equal(($('opportunities-results').innerHTML.match(/class="market-card selection-card"/g)||[]).length,2);
console.log('Selection multi-lot cards, pace, risk label, unchanged row count and filter hydration: OK');
